"""Async client for the official Clash Royale REST API."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)


class ClashRoyaleAPIError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"Clash Royale API error {status_code}: {message}")
        self.status_code = status_code
        self.message = message


class _TTLCache:
    def __init__(self, default_ttl: float = 60.0, max_size: int = 1024) -> None:
        self._data: dict[str, tuple[float, Any]] = {}
        self.default_ttl = default_ttl
        self.max_size = max_size

    def get(self, key: str) -> Any | None:
        item = self._data.get(key)
        if item is None:
            return None
        expires_at, value = item
        if time.monotonic() > expires_at:
            self._data.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        if len(self._data) >= self.max_size:
            # Drop expired or oldest quarter
            now = time.monotonic()
            expired = [k for k, (exp, _) in self._data.items() if exp <= now]
            for k in expired:
                self._data.pop(k, None)
            if len(self._data) >= self.max_size:
                for k in list(self._data.keys())[: self.max_size // 4]:
                    self._data.pop(k, None)
        self._data[key] = (time.monotonic() + (ttl or self.default_ttl), value)


def normalize_tag(tag: str) -> str:
    clean = tag.strip().upper().replace("O", "0")
    if not clean.startswith("#"):
        clean = f"#{clean}"
    return clean


class ClashRoyaleClient:
    def __init__(
        self,
        token: str,
        base_url: str = "https://api.clashroyale.com/v1",
        card_cache_dir: Path = Path("data/cards"),
    ) -> None:
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.card_cache_dir = card_cache_dir
        self.card_cache_dir.mkdir(parents=True, exist_ok=True)

        # Force IPv4 via local_address="0.0.0.0" so IP-bound Supercell keys don't hit IPv6 mismatches
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=1)
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(12.0, connect=6.0),
            transport=transport,
        )
        self._asset_client = httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=6.0),
            follow_redirects=True,
        )

        self._cache = _TTLCache(default_ttl=60.0, max_size=2048)
        self.cards_by_id: dict[int, dict[str, Any]] = {}

    async def close(self) -> None:
        await self._client.aclose()
        await self._asset_client.aclose()

    async def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        cache_ttl: float | None = None,
    ) -> Any:
        cache_key = f"{path}|{sorted(params.items()) if params else ''}"
        if cache_ttl:
            cached = self._cache.get(cache_key)
            if cached is not None:
                return cached

        resp = await self._client.get(path, params=params)
        if resp.status_code != 200:
            try:
                err = resp.json().get("message") or resp.text
            except Exception:
                err = resp.text
            raise ClashRoyaleAPIError(resp.status_code, str(err))

        data = resp.json()
        if cache_ttl:
            self._cache.set(cache_key, data, ttl=cache_ttl)
        return data

    async def load_cards_catalog(self) -> dict[int, dict[str, Any]]:
        """Load all cards & support (tower) troops metadata from official API."""
        data = await self._get("/cards", cache_ttl=3600.0)
        catalog: dict[int, dict[str, Any]] = {}
        for item in data.get("items", []):
            if "id" in item:
                catalog[int(item["id"])] = item
        for item in data.get("supportItems", []):
            if "id" in item:
                catalog[int(item["id"])] = item
        self.cards_by_id = catalog
        logger.info("Loaded %d cards/tower troops from Clash Royale API", len(catalog))
        return catalog

    async def get_player(self, player_tag: str) -> dict[str, Any]:
        tag = normalize_tag(player_tag)
        encoded = quote(tag, safe="")
        return await self._get(f"/players/{encoded}", cache_ttl=45.0)

    async def get_battlelog(self, player_tag: str) -> list[dict[str, Any]]:
        tag = normalize_tag(player_tag)
        encoded = quote(tag, safe="")
        data = await self._get(f"/players/{encoded}/battlelog", cache_ttl=20.0)
        return data if isinstance(data, list) else []

    async def search_clans(
        self,
        name: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        cleaned = name.strip()
        if len(cleaned) < 3:
            return []
        data = await self._get(
            "/clans",
            params={"name": cleaned, "limit": limit},
            cache_ttl=180.0,
        )
        return data.get("items", [])

    async def get_clan_members(self, clan_tag: str) -> list[dict[str, Any]]:
        tag = normalize_tag(clan_tag)
        encoded = quote(tag, safe="")
        data = await self._get(f"/clans/{encoded}/members", cache_ttl=180.0)
        return data.get("items", [])

    async def get_global_leaderboards(self, limit: int = 1000) -> list[dict[str, Any]]:
        """Fetch top Path of Legends & Trophy Road players for clanless/top lookup."""
        from datetime import datetime, timezone

        combined: dict[str, dict[str, Any]] = {}
        now = datetime.now(timezone.utc)
        prev_year = now.year if now.month > 1 else now.year - 1
        prev_month = now.month - 1 if now.month > 1 else 12
        prev_season = f"{prev_year:04d}-{prev_month:02d}"

        endpoints = [
            "/locations/global/pathoflegend/players",
            f"/locations/global/pathoflegend/{prev_season}/rankings/players",
            # Regional Path of Legends leaderboards (RU, US, JP, KR, DE, BR, FR) for wider clanless coverage
            "/locations/57000193/pathoflegend/players",
            "/locations/57000249/pathoflegend/players",
            "/locations/57000122/pathoflegend/players",
            "/locations/57000130/pathoflegend/players",
            "/locations/57000094/pathoflegend/players",
            "/locations/57000038/pathoflegend/players",
            "/locations/57000087/pathoflegend/players",
            "/locations/global/rankings/players",
        ]
        for ep in endpoints:
            try:
                data = await self._get(ep, params={"limit": limit}, cache_ttl=900.0)
                for p in data.get("items", []):
                    tag = p.get("tag")
                    if tag and tag not in combined:
                        combined[tag] = p
            except ClashRoyaleAPIError as exc:
                logger.warning("Leaderboard endpoint %s returned %s", ep, exc)
            except Exception as exc:
                logger.warning("Leaderboard endpoint %s failed: %s", ep, exc)
        return list(combined.values())

    async def ensure_card_icon(
        self,
        card_id: int,
        icon_url: str | None,
        variant: str = "base",
    ) -> Path | None:
        """Download and cache card PNG locally for instant Pillow deck rendering."""
        if not icon_url:
            return None
        suffix = f"_{variant}" if variant != "base" else ""
        dest = self.card_cache_dir / f"{card_id}{suffix}.png"
        if dest.exists() and dest.stat().st_size > 200:
            return dest

        try:
            resp = await self._asset_client.get(icon_url)
            if resp.status_code == 200 and resp.content:
                dest.write_bytes(resp.content)
                return dest
        except Exception as exc:
            logger.debug("Failed to download card icon %s: %s", icon_url, exc)
        return None
