"""Async SQLite storage for user API tokens, analytics, and leaderboard cache."""
from __future__ import annotations

import secrets
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite


_CONFUSABLES_TABLE = str.maketrans(
    {
        "ρ": "p",
        "α": "a",
        "υ": "u",
        "∂": "d",
        "ѕ": "s",
        "є": "e",
        "σ": "o",
        "τ": "t",
        "κ": "k",
        "ν": "v",
        "χ": "x",
        "ω": "w",
        "ι": "i",
        "ℓ": "l",
        "ø": "o",
        "ß": "b",
    }
)


def normalize_name(text: str) -> str:
    """Normalize stylized Unicode fonts and whitespace for resilient matching."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    # Remove invisible format / control chars
    cleaned = "".join(
        ch for ch in norm if unicodedata.category(ch) not in ("Cf", "Cc", "Mn")
    )
    return " ".join(cleaned.lower().translate(_CONFUSABLES_TABLE).split())


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(
            """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                username TEXT,
                source TEXT,
                api_token TEXT UNIQUE NOT NULL,
                created_at TEXT NOT NULL,
                lookups_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_users_api_token ON users(api_token);

            CREATE TABLE IF NOT EXISTS leaderboard_players (
                tag TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                name_norm TEXT NOT NULL,
                clan_tag TEXT,
                clan_name TEXT,
                trophies INTEGER DEFAULT 0,
                elo_rating INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_lb_name_norm ON leaderboard_players(name_norm);
            """
        )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not initialized")
        return self._conn

    async def get_or_create_user(
        self,
        telegram_id: int,
        username: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        cur = await self.conn.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cur.fetchone()
        if row is not None:
            if username and row["username"] != username:
                await self.conn.execute(
                    "UPDATE users SET username = ? WHERE telegram_id = ?",
                    (username, telegram_id),
                )
                await self.conn.commit()
            return dict(row)

        token = secrets.token_urlsafe(24)
        now = datetime.now(timezone.utc).isoformat()
        await self.conn.execute(
            """
            INSERT INTO users (telegram_id, username, source, api_token, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (telegram_id, username, source, token, now),
        )
        await self.conn.commit()
        return {
            "telegram_id": telegram_id,
            "username": username,
            "source": source,
            "api_token": token,
            "created_at": now,
            "lookups_count": 0,
        }

    async def regenerate_token(self, telegram_id: int) -> str:
        token = secrets.token_urlsafe(24)
        await self.conn.execute(
            "UPDATE users SET api_token = ? WHERE telegram_id = ?",
            (token, telegram_id),
        )
        await self.conn.commit()
        return token

    async def get_user_by_token(self, api_token: str) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM users WHERE api_token = ?", (api_token,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def increment_lookups(self, telegram_id: int) -> None:
        await self.conn.execute(
            "UPDATE users SET lookups_count = lookups_count + 1 WHERE telegram_id = ?",
            (telegram_id,),
        )
        await self.conn.commit()

    async def upsert_leaderboard_players(self, players: list[dict[str, Any]]) -> int:
        if not players:
            return 0
        now = datetime.now(timezone.utc).isoformat()
        rows = []
        for p in players:
            tag = p.get("tag")
            name = p.get("name")
            if not tag or not name:
                continue
            clan = p.get("clan") or {}
            rows.append(
                (
                    tag,
                    name,
                    normalize_name(name),
                    clan.get("tag"),
                    clan.get("name"),
                    int(p.get("trophies") or 0),
                    int(p.get("eloRating") or 0),
                    now,
                )
            )
        await self.conn.executemany(
            """
            INSERT INTO leaderboard_players
                (tag, name, name_norm, clan_tag, clan_name, trophies, elo_rating, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tag) DO UPDATE SET
                name = excluded.name,
                name_norm = excluded.name_norm,
                clan_tag = excluded.clan_tag,
                clan_name = excluded.clan_name,
                trophies = MAX(leaderboard_players.trophies, excluded.trophies),
                elo_rating = CASE
                    WHEN excluded.elo_rating > 0 THEN excluded.elo_rating
                    ELSE leaderboard_players.elo_rating
                END,
                updated_at = excluded.updated_at
            """,
            rows,
        )
        await self.conn.commit()
        return len(rows)

    async def get_all_leaderboard_players(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT tag, name, name_norm, clan_tag, clan_name, trophies, elo_rating FROM leaderboard_players"
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_stats(self) -> dict[str, int]:
        u = await (await self.conn.execute("SELECT COUNT(*) FROM users")).fetchone()
        l = await (
            await self.conn.execute("SELECT COALESCE(SUM(lookups_count), 0) FROM users")
        ).fetchone()
        lb = await (
            await self.conn.execute("SELECT COUNT(*) FROM leaderboard_players")
        ).fetchone()
        return {
            "users": int(u[0]) if u else 0,
            "lookups": int(l[0]) if l else 0,
            "leaderboard_cached": int(lb[0]) if lb else 0,
        }
