"""Unified entrypoint launching the Telegram bot, FastAPI server, and leaderboard indexer."""
from __future__ import annotations

import asyncio
import logging
import sys

import uvicorn
from aiogram import Bot
from aiogram.types import BotCommand, MenuButtonCommands

from app.api_server import RateLimiter, create_api_app
from app.bot import build_dispatcher
from app.client_hub import ClientDeckHub
from app.config import settings
from app.cr_api import ClashRoyaleClient
from app.db import Database
from app.lookup_service import LookupService
from app.ocr_engine import OCREngine


def _setup_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )


async def _leaderboard_sync_loop(lookup: LookupService, stop_event: asyncio.Event) -> None:
    logger = logging.getLogger("app.leaderboard_sync")
    while not stop_event.is_set():
        try:
            await lookup.sync_leaderboards()
        except Exception as exc:
            logger.warning("Leaderboard sync failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=3600.0)
        except asyncio.TimeoutError:
            continue


async def run() -> None:
    _setup_logging()
    logger = logging.getLogger("app.main")

    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing in .env")
    if not settings.cr_api_token:
        raise RuntimeError("CR_API_TOKEN is missing in .env")

    db = Database(settings.database_path)
    await db.init()

    cr = ClashRoyaleClient(
        token=settings.cr_api_token,
        base_url=settings.cr_api_base_url,
        card_cache_dir=settings.card_cache_dir,
    )
    await cr.load_cards_catalog()

    ocr = OCREngine(
        provider=settings.ocr_provider,
        vision_base_url=settings.vision_api_base_url,
        vision_api_key=settings.vision_api_key,
        vision_model=settings.vision_model,
    )
    await ocr.warmup()

    lookup = LookupService(cr=cr, db=db)
    rate_limiter = RateLimiter(settings.rate_limit_seconds)
    hub = ClientDeckHub()
    bot = Bot(token=settings.telegram_bot_token)
    dp = build_dispatcher(
        settings=settings,
        db=db,
        cr=cr,
        lookup=lookup,
        ocr=ocr,
        rate_limiter=rate_limiter,
        hub=hub,
    )

    api_app = create_api_app(
        settings=settings,
        db=db,
        cr=cr,
        lookup=lookup,
        ocr=ocr,
        bot=bot,
        rate_limiter=rate_limiter,
        hub=hub,
    )

    uvicorn_config = uvicorn.Config(
        app=api_app,
        host=settings.api_host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
    )
    api_server = uvicorn.Server(uvicorn_config)

    stop_event = asyncio.Event()
    lb_task = asyncio.create_task(_leaderboard_sync_loop(lookup, stop_event))

    me = await bot.get_me()
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="app", description="Приложение (окошко поверх игры)"),
            BotCommand(command="tg", description="Режим Telegram (без установки)"),
        ]
    )
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    logger.info("Starting @%s + HTTP API on http://%s:%d", me.username, settings.api_host, settings.api_port)

    try:
        await asyncio.gather(
            api_server.serve(),
            dp.start_polling(bot, handle_signals=False),
        )
    finally:
        stop_event.set()
        lb_task.cancel()
        api_server.should_exit = True
        await bot.session.close()
        await cr.close()
        await db.close()
        logger.info("Shutdown complete")


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
