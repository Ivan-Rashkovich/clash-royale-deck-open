"""FastAPI HTTP server powering 1-tap iPhone Shortcuts, Android overlays, and PC hotkey clients."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from aiogram import Bot
from aiogram.types import BufferedInputFile
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse

from app.client_hub import ClientDeckHub
from app.config import Settings
from app.cr_api import ClashRoyaleAPIError, ClashRoyaleClient
from app.db import Database
from app.deck_analyzer import DeckPrediction
from app.deck_renderer import render_deck_image, render_overlay_deck_image
from app.lookup_service import LookupService
from app.ocr_engine import OCREngine

logger = logging.getLogger(__name__)


class RateLimiter:
    def __init__(self, min_interval_sec: float) -> None:
        self.min_interval = min_interval_sec
        self._last_seen: dict[int, float] = {}

    def check(self, user_id: int) -> float:
        """Returns 0.0 if allowed, or remaining wait seconds if rate-limited."""
        now = time.monotonic()
        last = self._last_seen.get(user_id, 0.0)
        elapsed = now - last
        if elapsed < self.min_interval:
            return round(self.min_interval - elapsed, 1)
        self._last_seen[user_id] = now
        return 0.0


def create_api_app(
    *,
    settings: Settings,
    db: Database,
    cr: ClashRoyaleClient,
    lookup: LookupService,
    ocr: OCREngine,
    bot: Bot,
    rate_limiter: RateLimiter,
    hub: ClientDeckHub,
) -> FastAPI:
    app = FastAPI(
        title="Clash Royale Deck Open API",
        version="1.0.0",
        description="Free open-source Clash Royale deck lookup API for iPhone Shortcuts, Android & PC.",
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        stats = await db.get_stats()
        return {"status": "ok", "stats": stats}

    @app.get("/api/v1/client/events")
    async def client_events(
        request: Request,
        token: str = Query(..., description="Personal user token"),
    ) -> StreamingResponse:
        user = await db.get_user_by_token(token.strip())
        if user is None:
            raise HTTPException(status_code=403, detail="Invalid token")
        telegram_id = int(user["telegram_id"])
        q = hub.subscribe(telegram_id)

        async def _stream():
            try:
                _, ver = hub.get_latest_png(telegram_id)
                yield f"event: ready\ndata: {ver}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        new_ver = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"event: deck\ndata: {new_ver}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                hub.unsubscribe(telegram_id, q)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/v1/client/deck.png")
    async def client_deck_png(
        token: str = Query(..., description="Personal user token"),
    ) -> Response:
        user = await db.get_user_by_token(token.strip())
        if user is None:
            raise HTTPException(status_code=403, detail="Invalid token")
        png, ver = hub.get_latest_png(int(user["telegram_id"]))
        return Response(
            content=png,
            media_type="image/png",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "X-Deck-Version": str(ver),
            },
        )

    @app.post("/api/v1/client/test")
    async def client_test_frame(
        token: str = Query(..., description="Personal user token"),
    ) -> dict[str, Any]:
        from datetime import datetime

        user = await db.get_user_by_token(token.strip())
        if user is None:
            raise HTTPException(status_code=403, detail="Invalid token")
        now_str = datetime.now().strftime("%H:%M:%S")
        ver = hub.push_status(
            int(user["telegram_id"]),
            title=f"Окошко подключено! ({now_str})",
            subtitle="Зайди в Clash Royale — колода появится здесь",
            accent=(126, 231, 135),
        )
        return {"ok": True, "version": ver}

    async def _push_deck_to_client(telegram_id: int, prediction: DeckPrediction) -> None:
        try:
            img = await render_overlay_deck_image(prediction, cr)
            hub.push_image(telegram_id, img)
        except Exception as exc:
            logger.warning("Failed to render overlay deck for user %s: %s", telegram_id, exc)

    async def _push_deck_to_telegram(telegram_id: int, prediction: DeckPrediction) -> None:
        try:
            png_bytes = await render_deck_image(prediction, cr)
            photo = BufferedInputFile(png_bytes, filename="deck.png")
            await bot.send_photo(
                chat_id=telegram_id,
                photo=photo,
                caption=prediction.format_telegram_caption(),
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.warning("Failed to push deck photo to TG user %s: %s", telegram_id, exc)

    async def _push_notice_to_telegram(telegram_id: int, text: str) -> None:
        try:
            await bot.send_message(chat_id=telegram_id, text=text)
        except Exception as exc:
            logger.debug("Failed to push notice to TG user %s: %s", telegram_id, exc)

    @app.post("/api/v1/lookup")
    async def lookup_screenshot(
        request: Request,
        token: str | None = Query(default=None, description="Personal user token from /setup"),
        fmt: str = Query(default="json", alias="format", pattern="^(json|text|image)$"),
        crop: str = Query(default="full", pattern="^(full|hud)$"),
        send_tg: bool | None = Query(
            default=None,
            description="Auto: suppresses Telegram push while native overlay app is connected",
        ),
        x_user_token: str | None = Header(default=None),
    ):
        user_token = (x_user_token or token or "").strip()
        if not user_token:
            raise HTTPException(status_code=401, detail="Missing token (use ?token=... or X-User-Token)")

        user = await db.get_user_by_token(user_token)
        if user is None:
            raise HTTPException(status_code=403, detail="Invalid user token. Get a new one in /setup")

        telegram_id = int(user["telegram_id"])
        should_send_tg = (not hub.is_connected(telegram_id)) if send_tg is None else send_tg

        wait_sec = rate_limiter.check(telegram_id)
        if wait_sec > 0:
            msg = f"Подожди {wait_sec} сек перед следующим запросом."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=429)
            raise HTTPException(status_code=429, detail=msg)

        # Support BOTH multipart/form-data (file upload) AND raw binary image body (iOS Shortcuts native File body)
        content_type = (request.headers.get("content-type") or "").lower()
        image_bytes: bytes = b""
        if "multipart/form-data" in content_type:
            form = await request.form()
            for _, value in form.items():
                if hasattr(value, "read"):
                    image_bytes = await value.read()
                    break
        else:
            image_bytes = await request.body()

        if not image_bytes or len(image_bytes) < 500:
            msg = "Скриншот не получен или повреждён."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=400)
            raise HTTPException(status_code=400, detail=msg)

        if len(image_bytes) > 12 * 1024 * 1024:
            msg = "Слишком большой файл (лимит 12 МБ)."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=413)
            raise HTTPException(status_code=413, detail=msg)

        try:
            ocr_res = await ocr.extract_opponent(image_bytes, pre_cropped_hud=(crop == "hud"))
        except Exception as exc:
            logger.exception("OCR failed")
            msg = f"Ошибка чтения скриншота: {exc}"
            if fmt == "text":
                return PlainTextResponse(msg, status_code=422)
            raise HTTPException(status_code=422, detail=msg)

        logger.info(
            "API OCR user=%s -> name=%r clan=%r clanless=%s conf=%.2f raw=%s",
            telegram_id,
            ocr_res.player_name,
            ocr_res.clan_name,
            ocr_res.is_clanless,
            ocr_res.confidence,
            ocr_res.raw_lines,
        )

        if not ocr_res.player_name and not ocr_res.clan_name:
            msg = "Не удалось прочитать ник соперника со скриншота."
            # For auto-scan ReplayKit frames (crop=hud), ignore non-battle screens silently!
            if crop != "hud":
                hub.push_status(telegram_id, "Ник не прочитан", "Сделай скрин в начале боя")
                if should_send_tg:
                    asyncio.create_task(_push_notice_to_telegram(telegram_id, f"❌ {msg}"))
            if fmt == "text":
                return PlainTextResponse(msg, status_code=404)
            return JSONResponse(
                status_code=404,
                content={"ok": False, "error": msg, "ocr_raw": ocr_res.raw_lines},
            )

        try:
            prediction = None
            for q in ocr_res.all_lookup_queries():
                prediction = await lookup.lookup(q)
                if prediction is not None:
                    break
        except ClashRoyaleAPIError as exc:
            logger.error("CR API error during lookup: %s", exc)
            msg = f"Ошибка Clash Royale API ({exc.status_code}). Попробуй через пару секунд."
            hub.push_status(telegram_id, "Ошибка Clash Royale API", f"Код {exc.status_code}")
            if should_send_tg:
                asyncio.create_task(_push_notice_to_telegram(telegram_id, f"⚠️ {msg}"))
            if fmt == "text":
                return PlainTextResponse(msg, status_code=502)
            raise HTTPException(status_code=502, detail=msg)

        if prediction is None:
            if ocr_res.is_clanless:
                msg = (
                    f"Игрок «{ocr_res.player_name or '?'}» без клана и пока не найден в локальной базе."
                )
                hub.push_status(
                    telegram_id,
                    "Игрок без клана",
                    f"{ocr_res.player_name or '?'} — пока нет в базе",
                    accent=(255, 195, 90),
                )
            elif ocr_res.clan_name and len(ocr_res.clan_name.strip()) < 3:
                msg = (
                    f"Клан «{ocr_res.clan_name}» короче 3 символов (официальный API не ищет такие кланы), "
                    f"а игрок «{ocr_res.player_name or '?'}» пока не попал в локальную базу."
                )
                hub.push_status(
                    telegram_id,
                    f"Короткий клан ({ocr_res.clan_name})",
                    "Supercell API не ищет кланы короче 3 символов",
                    accent=(255, 195, 90),
                )
            else:
                seen = f"{ocr_res.player_name or '?'} / {ocr_res.clan_name or 'без клана'}"
                msg = f"Игрок не найден ({seen})."
                if crop != "hud":
                    hub.push_status(telegram_id, "Игрок не найден", seen)
            if should_send_tg and crop != "hud":
                asyncio.create_task(_push_notice_to_telegram(telegram_id, f"❌ {msg}"))
            if fmt == "text":
                return PlainTextResponse(msg, status_code=404)
            return JSONResponse(
                status_code=404,
                content={
                    "ok": False,
                    "error": msg,
                    "ocr": {
                        "player_name": ocr_res.player_name,
                        "clan_name": ocr_res.clan_name,
                        "trophies": ocr_res.trophies,
                        "raw_lines": ocr_res.raw_lines,
                    },
                },
            )

        await db.increment_lookups(telegram_id)
        asyncio.create_task(_push_deck_to_client(telegram_id, prediction))

        notif_text = prediction.format_notification_text()
        if fmt == "image":
            png_bytes = await render_deck_image(prediction, cr)
            if should_send_tg:
                asyncio.create_task(_push_deck_to_telegram(telegram_id, prediction))
            return Response(content=png_bytes, media_type="image/png")

        if should_send_tg:
            asyncio.create_task(_push_deck_to_telegram(telegram_id, prediction))

        if fmt == "text":
            return PlainTextResponse(notif_text, status_code=200)

        return {
            "ok": True,
            "notification_text": notif_text,
            "player": {
                "tag": prediction.player_tag,
                "name": prediction.player_name,
                "clan": prediction.clan_name,
                "trophies": prediction.trophies,
            },
            "avg_elixir": prediction.avg_elixir,
            "mode": prediction.mode_label,
            "last_played_ago": prediction.last_played_ago,
            "tower_troop": prediction.tower_troop.ru_name if prediction.tower_troop else None,
            "cards": [
                {
                    "id": c.id,
                    "name": c.name,
                    "ru_name": c.ru_name,
                    "elixir": c.elixir,
                    "is_evo": c.is_evo,
                    "is_hero": c.is_hero,
                }
                for c in prediction.cards
            ],
            "ocr": {
                "player_name": ocr_res.player_name,
                "clan_name": ocr_res.clan_name,
                "trophies": ocr_res.trophies,
                "confidence": round(ocr_res.confidence, 3),
            },
        }

    return app
