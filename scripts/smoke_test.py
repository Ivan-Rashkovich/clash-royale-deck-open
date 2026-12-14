"""End-to-end live smoke test: CR API -> Leaderboard -> Deck Analyzer -> Pillow Render -> OCR."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Ensure repo root is on sys.path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.api_server import RateLimiter, create_api_app
from app.bot import build_dispatcher
from app.client_hub import ClientDeckHub
from app.config import settings
from app.cr_api import ClashRoyaleClient
from app.db import Database
from app.deck_renderer import render_deck_image
from app.lookup_service import LookupQuery, LookupService
from app.ocr_engine import OCREngine
from aiogram import Bot


async def main() -> None:
    db = Database(settings.database_path)
    await db.init()
    cr = ClashRoyaleClient(
        token=settings.cr_api_token,
        base_url=settings.cr_api_base_url,
        card_cache_dir=settings.card_cache_dir,
    )
    ocr = OCREngine(provider=settings.ocr_provider)
    lookup = LookupService(cr=cr, db=db)

    try:
        catalog = await cr.load_cards_catalog()
        print(f"[OK] Loaded {len(catalog)} cards/tower troops")

        lb_count = await lookup.sync_leaderboards()
        print(f"[OK] Synced {lb_count} global leaderboard players")

        players = await db.get_all_leaderboard_players()
        sample = next((p for p in players if p.get("clan_name")), players[0] if players else None)
        assert sample is not None, "No leaderboard players found"
        print(f"[INFO] Testing real lookup for: {sample['name']} ({sample['tag']}) | clan={sample.get('clan_name')}")

        # Test lookup via name + clan (just like OCR will do!)
        pred = await lookup.lookup(
            LookupQuery(
                player_name=sample["name"],
                clan_name=sample.get("clan_name"),
                trophies=sample.get("trophies"),
            )
        )
        assert pred is not None, "Lookup returned None"
        print(f"[OK] Found {pred.player_name} ({pred.player_tag}) | avg_elixir={pred.avg_elixir} | source={pred.source}")
        print("[OK] iPhone notification preview:")
        print(pred.format_notification_text())

        png_bytes = await render_deck_image(pred, cr)
        preview_path = Path("data/test_deck_preview.png")
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        preview_path.write_bytes(png_bytes)
        print(f"[OK] Rendered deck PNG ({len(png_bytes)} bytes) -> {preview_path}")

        await ocr.warmup()
        print("[OK] RapidOCR ONNX engine warmed up")

        # Verify bot + FastAPI + ClientDeckHub wiring
        bot = Bot(token=settings.telegram_bot_token)
        rl = RateLimiter(settings.rate_limit_seconds)
        hub = ClientDeckHub()
        dp = build_dispatcher(settings=settings, db=db, cr=cr, lookup=lookup, ocr=ocr, rate_limiter=rl, hub=hub)
        api_app = create_api_app(settings=settings, db=db, cr=cr, lookup=lookup, ocr=ocr, bot=bot, rate_limiter=rl, hub=hub)
        assert dp is not None and api_app is not None
        me = await bot.get_me()
        print(f"[OK] Bot & FastAPI wired cleanly (@{me.username})")
        await bot.session.close()
    finally:
        await cr.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
