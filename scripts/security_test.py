"""Security regression tests: SQLi, HTML injection, PNG decompression bomb, SSE cap & API limits."""
from __future__ import annotations

import asyncio
import io
import struct
import tempfile
import zlib
from pathlib import Path

from app.client_hub import MAX_SUBSCRIBERS_PER_USER, ClientDeckHub
from app.db import Database
from app.deck_analyzer import CardInfo, DeckPrediction
from app.ocr_engine import _decode_image, _sanitize_ocr_text


def _make_png_bomb_header(width: int = 20000, height: int = 20000) -> bytes:
    """Create a tiny valid-header PNG claiming 20000x20000 pixels (~1.2 GB uncompressed!)."""
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b"")


async def test_sqli() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "sec.db")
        await db.init()
        try:
            u = await db.get_or_create_user(12345, username="'; DROP TABLE users;--")
            evil_token = "' OR '1'='1"
            assert await db.get_user_by_token(evil_token) is None, "SQLi bypassed token lookup!"
            assert await db.get_user_by_token(u["api_token"]) is not None

            await db.upsert_leaderboard_players(
                [
                    {
                        "tag": "#TEST1",
                        "name": "'; DROP TABLE leaderboard_players;--",
                        "clan": {"tag": "#CL1", "name": "'); DELETE FROM users;--"},
                        "trophies": 9000,
                    }
                ]
            )
            stats = await db.get_stats()
            assert stats["users"] == 1 and stats["leaderboard_cached"] == 1
        finally:
            await db.close()
    print("[PASS] SQL injection defense (parameterized queries)")


def test_png_bomb_and_corrupt_files() -> None:
    bomb = _make_png_bomb_header(20000, 20000)
    assert len(bomb) < 1024
    try:
        _decode_image(bomb)
        raise AssertionError("PNG decompression bomb was NOT rejected!")
    except ValueError:
        pass

    for payload in (b"<script>alert(1)</script>" * 50, b"\x00\xff" * 400):
        try:
            _decode_image(payload)
            raise AssertionError("Non-image payload was NOT rejected!")
        except ValueError:
            pass
    print("[PASS] PNG decompression bomb (20000x20000) & malformed file defense")


def test_html_and_bidi_sanitization() -> None:
    evil = "</b><a href=\"https://evil.test\">\u202eClick</a><b>" + "A" * 100
    sanitized = _sanitize_ocr_text(evil)
    assert "\u202e" not in sanitized
    assert len(sanitized) <= 64

    pred = DeckPrediction(
        player_tag="#TEST",
        player_name="<a href='https://evil.test'>BadNick</a>",
        clan_name="<b>BadClan</b>",
        trophies=9000,
        cards=[CardInfo(id=1, name="Zap", ru_name="Разряд", elixir=2, level=15)],
        tower_troop=None,
        avg_elixir=2.0,
        games_with_deck=1,
        wins=1,
        losses=0,
        mode_label="Ranked",
        last_played_ago="1 мин назад",
        source="battlelog",
    )
    cap = pred.format_telegram_caption()
    assert "<a href=" not in cap, "Unescaped HTML link in Telegram caption!"
    assert "&lt;a href=" in cap
    print("[PASS] HTML injection & bidi-override sanitization")


def test_sse_subscriber_cap() -> None:
    hub = ClientDeckHub()
    queues = [hub.subscribe(777) for _ in range(MAX_SUBSCRIBERS_PER_USER + 2)]
    assert queues[0].get_nowait() == -1
    assert queues[1].get_nowait() == -1
    assert queues[-1].empty()
    print(f"[PASS] ClientDeckHub SSE cap (max {MAX_SUBSCRIBERS_PER_USER} per user)")


async def main() -> None:
    await test_sqli()
    test_png_bomb_and_corrupt_files()
    test_html_and_bidi_sanitization()
    test_sse_subscriber_cap()
    print("\nALL SECURITY CHECKS PASSED!")


if __name__ == "__main__":
    asyncio.run(main())
