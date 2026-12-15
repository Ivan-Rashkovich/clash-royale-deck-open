"""FastAPI HTTP server powering 1-tap iPhone Shortcuts, Android overlays, and PC hotkey clients."""
from __future__ import annotations

import asyncio
from collections import deque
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

MAX_FULL_UPLOAD_BYTES = 8 * 1024 * 1024   # 8 MB for full screenshots
MAX_HUD_UPLOAD_BYTES = 512 * 1024         # 512 KB for ReplayKit HUD crops


class _AuthFailGuard:
    """Blocks brute-force token guessing per client IP."""

    def __init__(self, max_fails: int = 20, window_sec: float = 60.0) -> None:
        self.max_fails = max_fails
        self.window_sec = window_sec
        self._fails: dict[str, deque[float]] = {}

    def _prune(self, ip: str, now: float) -> deque[float]:
        q = self._fails.get(ip)
        if q is None:
            q = deque()
            self._fails[ip] = q
        cutoff = now - self.window_sec
        while q and q[0] < cutoff:
            q.popleft()
        if len(self._fails) > 4096:
            stale = [k for k, v in self._fails.items() if not v or v[-1] < cutoff]
            for k in stale:
                self._fails.pop(k, None)
        return q

    def is_blocked(self, ip: str) -> bool:
        now = time.monotonic()
        return len(self._prune(ip, now)) >= self.max_fails

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        self._prune(ip, now).append(now)


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def _extract_token(
    request: Request,
    query_token: str | None,
    x_api_token: str | None = None,
    x_user_token: str | None = None,
) -> str:
    auth = request.headers.get("authorization") or ""
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    return (x_api_token or x_user_token or bearer or query_token or "").strip()


async def _read_body_limited(request: Request, max_bytes: int) -> bytes:
    """Stream request body with a hard byte cap BEFORE loading it all into RAM."""
    cl = request.headers.get("content-length")
    if cl:
        try:
            if int(cl) > max_bytes:
                raise HTTPException(status_code=413, detail="Слишком большой файл.")
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail="Слишком большой файл.")
        chunks.append(chunk)
    return b"".join(chunks)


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
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    auth_guard = _AuthFailGuard(max_fails=20, window_sec=60.0)
    test_rate_limiter = RateLimiter(min_interval_sec=1.5)
    last_hud_seen: dict[int, tuple[str, float]] = {}  # telegram_id -> (norm_key, monotonic_ts)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    async def _require_user(
        request: Request,
        query_token: str | None,
        x_api_token: str | None = None,
        x_user_token: str | None = None,
    ) -> dict[str, Any]:
        ip = _client_ip(request)
        if auth_guard.is_blocked(ip):
            raise HTTPException(status_code=429, detail="Too many invalid token attempts")
        tok = _extract_token(request, query_token, x_api_token, x_user_token)
        if not tok:
            raise HTTPException(status_code=401, detail="Missing token (use X-API-Token header or ?token=...)")
        user = await db.get_user_by_token(tok)
        if user is None:
            auth_guard.record_failure(ip)
            raise HTTPException(status_code=403, detail="Invalid token")
        return user

    @app.get("/health")
    async def health() -> dict[str, Any]:
        stats = await db.get_stats()
        return {"status": "ok", "stats": stats}

    @app.get("/api/v1/client/events")
    async def client_events(
        request: Request,
        token: str | None = Query(default=None, description="Personal user token"),
        x_api_token: str | None = Header(default=None),
        x_user_token: str | None = Header(default=None),
    ) -> StreamingResponse:
        user = await _require_user(request, token, x_api_token, x_user_token)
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
                        if new_ver < 0:
                            break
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
        request: Request,
        token: str | None = Query(default=None, description="Personal user token"),
        x_api_token: str | None = Header(default=None),
        x_user_token: str | None = Header(default=None),
    ) -> Response:
        user = await _require_user(request, token, x_api_token, x_user_token)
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
        request: Request,
        token: str | None = Query(default=None, description="Personal user token"),
        x_api_token: str | None = Header(default=None),
        x_user_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        from datetime import datetime

        user = await _require_user(request, token, x_api_token, x_user_token)
        telegram_id = int(user["telegram_id"])
        wait_sec = test_rate_limiter.check(telegram_id)
        if wait_sec > 0:
            raise HTTPException(status_code=429, detail=f"Wait {wait_sec}s")
        now_str = datetime.now().strftime("%H:%M:%S")
        ver = hub.push_status(
            telegram_id,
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
        manual: bool = Query(default=False, description="True when triggered explicitly by ▶ button in PiP"),
        send_tg: bool | None = Query(
            default=None,
            description="Auto: suppresses Telegram push while native overlay app is connected",
        ),
        x_api_token: str | None = Header(default=None),
        x_user_token: str | None = Header(default=None),
    ):
        user = await _require_user(request, token, x_api_token, x_user_token)
        telegram_id = int(user["telegram_id"])
        should_send_tg = (not hub.is_connected(telegram_id)) if send_tg is None else send_tg

        wait_sec = rate_limiter.check(telegram_id)
        if wait_sec > 0:
            msg = f"Подожди {wait_sec} сек перед следующим запросом."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=429)
            raise HTTPException(status_code=429, detail=msg)

        max_bytes = MAX_HUD_UPLOAD_BYTES if crop == "hud" else MAX_FULL_UPLOAD_BYTES

        # Support BOTH multipart/form-data (file upload) AND raw binary image body (iOS Shortcuts native File body)
        content_type = (request.headers.get("content-type") or "").lower()
        image_bytes: bytes = b""
        if "multipart/form-data" in content_type:
            cl = request.headers.get("content-length")
            if cl:
                try:
                    if int(cl) > max_bytes + 65536:
                        msg = "Слишком большой файл."
                        if fmt == "text":
                            return PlainTextResponse(msg, status_code=413)
                        raise HTTPException(status_code=413, detail=msg)
                except ValueError:
                    pass
            form = await request.form()
            for _, value in form.items():
                if hasattr(value, "read"):
                    image_bytes = await value.read(max_bytes + 1)
                    break
        else:
            try:
                image_bytes = await _read_body_limited(request, max_bytes)
            except HTTPException:
                msg = "Слишком большой файл."
                if fmt == "text":
                    return PlainTextResponse(msg, status_code=413)
                raise

        if not image_bytes or len(image_bytes) < 500:
            msg = "Скриншот не получен или повреждён."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=400)
            raise HTTPException(status_code=400, detail=msg)

        if len(image_bytes) > max_bytes:
            msg = "Слишком большой файл."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=413)
            raise HTTPException(status_code=413, detail=msg)

        try:
            ocr_res = await ocr.extract_opponent(image_bytes, pre_cropped_hud=(crop == "hud"))
        except ValueError as exc:
            msg = str(exc)
            if fmt == "text":
                return PlainTextResponse(msg, status_code=400)
            raise HTTPException(status_code=400, detail=msg)
        except Exception:
            logger.exception("OCR failed for user=%s", telegram_id)
            msg = "Не удалось прочитать изображение."
            if fmt == "text":
                return PlainTextResponse(msg, status_code=422)
            raise HTTPException(status_code=422, detail=msg)

        if crop != "hud":
            logger.info(
                "API OCR user=%s -> name=%r clan=%r clanless=%s conf=%.2f",
                telegram_id,
                ocr_res.player_name,
                ocr_res.clan_name,
                ocr_res.is_clanless,
                ocr_res.confidence,
            )
        else:
            logger.info(
                "API HUD %s user=%s -> detected=%s conf=%.2f",
                "manual" if manual else "auto",
                telegram_id,
                bool(ocr_res.player_name or ocr_res.clan_name),
                ocr_res.confidence,
            )
            # Deduplicate repeated auto-scan frames of the exact same opponent during an ongoing match
            if not manual:
                hud_key = f"{(ocr_res.player_name or '').strip().lower()}|{(ocr_res.clan_name or '').strip().lower()}"
                if hud_key != "|":
                    prev = last_hud_seen.get(telegram_id)
                    now_mono = time.monotonic()
                    if prev and prev[0] == hud_key and (now_mono - prev[1]) < 90.0:
                        return JSONResponse(status_code=200, content={"ok": True, "cached": True})

        if not ocr_res.player_name and not ocr_res.clan_name:
            msg = "Не удалось прочитать ник соперника со скриншота."
            # For background auto-scan (crop=hud & not manual), ignore non-battle screens silently.
            # When triggered manually via ▶ in PiP, show a clear hint inside the PiP window!
            if crop != "hud" or manual:
                hint = (
                    "Отодвинь окошко от ника соперника вверху слева"
                    if manual
                    else "Сделай скрин в начале боя"
                )
                hub.push_status(telegram_id, "Ник не прочитан", hint)
                if should_send_tg and crop != "hud":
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
                if crop != "hud" or manual:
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
        if crop == "hud":
            hud_key = f"{(ocr_res.player_name or '').strip().lower()}|{(ocr_res.clan_name or '').strip().lower()}"
            if hud_key != "|":
                last_hud_seen[telegram_id] = (hud_key, time.monotonic())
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
