"""Telegram bot interface built with aiogram 3."""
from __future__ import annotations

import html
import logging
from io import BytesIO
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.api_server import RateLimiter
from app.client_hub import ClientDeckHub
from app.config import Settings
from app.cr_api import ClashRoyaleAPIError, ClashRoyaleClient
from app.db import Database
from app.deck_renderer import render_deck_image, render_overlay_deck_image
from app.lookup_service import LookupService, is_player_tag, parse_manual_query
from app.ocr_engine import OCREngine

logger = logging.getLogger(__name__)


def _main_keyboard(github_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🪟 Приложение CR Deck Open (окошко)",
                    callback_data="setup:app",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📱 Режим Telegram (без установки)",
                    callback_data="setup:iphone",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔍 Ручной поиск",
                    callback_data="setup:manual",
                ),
                InlineKeyboardButton(
                    text="💻 Код",
                    url=github_url,
                ),
            ],
        ]
    )


def _app_menu_keyboard(connect_link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Скопировать ключ для приложения",
                    copy_text=CopyTextButton(text=connect_link),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🍎 iPhone через ПК (бесплатно)",
                    callback_data="setup:ios_pc",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🍎 iPhone через сертификат",
                    callback_data="setup:ios_cert",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🤖 Android / 💻 ПК",
                    callback_data="setup:other",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 Сбросить токен",
                    callback_data="setup:regen",
                ),
                InlineKeyboardButton(
                    text="⬅️ Меню",
                    callback_data="setup:home",
                ),
            ],
        ]
    )


def _tg_mode_keyboard(text_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Скопировать ссылку для Команд",
                    copy_text=CopyTextButton(text=text_url),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 Сбросить токен",
                    callback_data="setup:regen",
                ),
                InlineKeyboardButton(
                    text="⬅️ Меню",
                    callback_data="setup:home",
                ),
            ],
        ]
    )


def build_dispatcher(
    *,
    settings: Settings,
    db: Database,
    cr: ClashRoyaleClient,
    lookup: LookupService,
    ocr: OCREngine,
    rate_limiter: RateLimiter,
    hub: ClientDeckHub,
) -> Dispatcher:
    dp = Dispatcher()
    router = Router()

    def _base_url() -> str:
        return (
            settings.public_base_url.rstrip("/")
            if settings.public_base_url
            else f"http://YOUR_SERVER_IP:{settings.api_port}"
        )

    def _api_endpoint_url(user_token: str, fmt: str = "text") -> str:
        return f"{_base_url()}/api/v1/lookup?token={user_token}&format={fmt}"

    def _app_connect_link(user_token: str) -> str:
        return f"crdeckopen://connect?server={quote(_base_url(), safe='')}&token={user_token}"

    def _home_text() -> str:
        return (
            "⚔️ <b>Clash Royale Deck Open</b> — бесплатный бот от Никиты.\n\n"
            "• 🪟 <b>Приложение</b> — плавающее окошко поверх боя + звук КР + авто-скан\n"
            "• 📱 <b>Режим Telegram</b> — без установки, пуш с колодой за 1 тап\n"
            "• 🔍 <b>Вручную</b> — просто отправь сюда скрин, <code>#ТЕГ</code> или <code>Ник / Клан</code>"
        )

    def _iphone_tg_guide_text(user_token: str) -> str:
        url_text = _api_endpoint_url(user_token, fmt="text")
        return (
            "<b>📱 Режим Telegram (1 минута)</b>\n\n"
            "1. Нажми <b>«📋 Скопировать ссылку»</b> ниже.\n"
            "2. Открой <b>«Команды» (Shortcuts)</b> → <b>«+»</b> → 2 действия:\n"
            "   • <b>Сделать снимок экрана</b>\n"
            "   • <b>Получить содержимое URL</b> → вставь ссылку → <code>&gt;</code> → Метод <b>POST</b> → Тело <b>Файл</b> → <i>Снимок экрана</i>\n"
            "3. Привяжи к <b>2 тапам по спинке</b> (Настройки → Универсальный доступ → Касание → Касание задней панели).\n\n"
            f"<pre>{html.escape(url_text)}</pre>"
        )

    def _app_intro_text() -> str:
        return (
            "<b>🪟 Приложение CR Deck Open</b>\n\n"
            "• Плавающее окошко с 8 картами поверх Clash Royale\n"
            "• 🔊 Звук игры сохраняется • 🤖 Авто-скан экрана\n"
            "• 🔇 Пуши в Telegram отключаются, пока окошко открыто\n\n"
            "Нажми <b>«📋 Скопировать ключ»</b> (если приложение уже стоит) или выбери способ установки:"
        )

    def _ios_pc_guide_text(user_token: str) -> str:
        link = _app_connect_link(user_token)
        return (
            "<b>🍎 iPhone через ПК (бесплатно)</b>\n\n"
            "1. Поставь на ПК <b>Sideloadly</b> (+ web iTunes и iCloud).\n"
            "2. Подключи iPhone кабелем и залей <code>CRDeckOpen-Full.ipa</code> (или <code>Lite.ipa</code>).\n"
            "3. На iPhone: <i>Настройки → Основные → VPN и управление устройством → Доверять</i>.\n"
            "4. Скопируй ключ кнопкой ниже → открой <b>CR Deck Open</b> → <b>Вставить ключ</b>.\n\n"
            f"<pre>{html.escape(link)}</pre>"
        )

    def _ios_cert_guide_text(user_token: str) -> str:
        link = _app_connect_link(user_token)
        return (
            "<b>🍎 iPhone через сертификат (без ПК)</b>\n\n"
            "1. Скачай официальный <code>CRDeckOpen-Full.ipa</code> и подпиши в <b>ESign / Scarlet / TrollStore</b>.\n"
            "2. Скопируй ключ кнопкой ниже → открой <b>CR Deck Open</b> → <b>Вставить ключ</b>.\n"
            "3. Подтверди адрес сервера, нажми <b>Открыть окошко</b> и <b>Авто-скан</b>.\n\n"
            "🛡 <i>Мы никогда не раздаём чужие сертификаты и <code>.mobileconfig</code> профили. Не ставь сомнительные MDM/VPN-профили!</i>\n\n"
            f"<pre>{html.escape(link)}</pre>"
        )

    def _other_platforms_text(user_token: str) -> str:
        text_url = _api_endpoint_url(user_token, fmt="text")
        return (
            "<b>🤖 Android / 💻 ПК (эмуляторы)</b>\n\n"
            "• <b>ПК:</b> скрипт <code>clients/pc_hotkey.py</code> (клавиша <code>F8</code> в бою).\n"
            "• <b>Android:</b> через MacroDroid / Tasker на ссылку ниже (отдельный <code>.apk</code> скоро).\n\n"
            f"<pre>{html.escape(text_url)}</pre>"
        )

    @router.message(CommandStart())
    async def cmd_start(message: Message, command: CommandObject) -> None:
        if not message.from_user:
            return
        source = (command.args or "").strip()[:64] or None
        await db.get_or_create_user(
            telegram_id=message.from_user.id,
            username=message.from_user.username,
            source=source,
        )
        await message.answer(
            _home_text(),
            parse_mode="HTML",
            reply_markup=_main_keyboard(settings.github_repo_url),
        )

    @router.message(Command("app", "setup"))
    async def cmd_setup(message: Message) -> None:
        if not message.from_user:
            return
        user = await db.get_or_create_user(
            telegram_id=message.from_user.id,
            username=message.from_user.username,
        )
        await message.answer(
            _app_intro_text(),
            parse_mode="HTML",
            reply_markup=_app_menu_keyboard(_app_connect_link(user["api_token"])),
        )

    @router.message(Command("tg", "iphone"))
    async def cmd_tg_mode(message: Message) -> None:
        if not message.from_user:
            return
        user = await db.get_or_create_user(
            telegram_id=message.from_user.id,
            username=message.from_user.username,
        )
        tok = user["api_token"]
        await message.answer(
            _iphone_tg_guide_text(tok),
            parse_mode="HTML",
            reply_markup=_tg_mode_keyboard(_api_endpoint_url(tok, fmt="text")),
        )

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        await message.answer(
            "<b>📖 Помощь — Clash Royale Deck Open</b>\n\n"
            "• Нажми /start чтобы выбрать режим (Приложение или Telegram)\n"
            "• Отправь <code>#ТЕГ</code>, <code>Ник / Клан</code> или <b>скриншот боя</b> для ручного поиска\n\n"
            f"🔗 Исходный код (MIT, открыт для проверки): {settings.github_repo_url}\n"
            "<i>Неофициальный проект, использует официальный Clash Royale API и не связан с Supercell.</i>",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    @router.callback_query(F.data.startswith("setup:"))
    async def on_setup_callback(cb: CallbackQuery) -> None:
        if not cb.from_user or not cb.message:
            return
        action = (cb.data or "").split(":", 1)[1]
        user = await db.get_or_create_user(
            telegram_id=cb.from_user.id,
            username=cb.from_user.username,
        )
        tok = user["api_token"]

        if action == "home":
            await cb.message.answer(
                _home_text(),
                parse_mode="HTML",
                reply_markup=_main_keyboard(settings.github_repo_url),
            )
        elif action == "app":
            await cb.message.answer(
                _app_intro_text(),
                parse_mode="HTML",
                reply_markup=_app_menu_keyboard(_app_connect_link(tok)),
            )
        elif action == "ios_pc":
            await cb.message.answer(
                _ios_pc_guide_text(tok),
                parse_mode="HTML",
                reply_markup=_app_menu_keyboard(_app_connect_link(tok)),
            )
        elif action == "ios_cert":
            await cb.message.answer(
                _ios_cert_guide_text(tok),
                parse_mode="HTML",
                reply_markup=_app_menu_keyboard(_app_connect_link(tok)),
            )
        elif action == "iphone":
            await cb.message.answer(
                _iphone_tg_guide_text(tok),
                parse_mode="HTML",
                reply_markup=_tg_mode_keyboard(_api_endpoint_url(tok, fmt="text")),
            )
        elif action == "other":
            await cb.message.answer(
                _other_platforms_text(tok),
                parse_mode="HTML",
                reply_markup=_tg_mode_keyboard(_api_endpoint_url(tok, fmt="text")),
            )
        elif action == "manual":
            await cb.message.answer(
                "<b>🔍 Ручной поиск колоды</b>\n\n"
                "Отправь сообщение в одном из форматов:\n"
                "• <code>#2PP</code> — по тегу игрока\n"
                "• <code>Ник / Название клана</code> — поиск через клан\n"
                "• Или просто отправь <b>скриншот начала боя</b> сюда в чат.",
                parse_mode="HTML",
            )
        elif action == "regen":
            new_token = await db.regenerate_token(cb.from_user.id)
            await cb.message.answer(
                "🔄 Токен обновлён! Старые ссылки и подключения больше не работают.",
                reply_markup=_app_menu_keyboard(_app_connect_link(new_token)),
            )
        await cb.answer()

    async def _handle_manual_lookup(message: Message, raw_query: str) -> None:
        if not message.from_user:
            return
        wait = rate_limiter.check(message.from_user.id)
        if wait > 0:
            await message.answer(f"⏳ Подожди {wait} сек перед следующим запросом.")
            return

        status_msg = await message.answer("🔍 Ищу игрока и последние бои...")
        query = parse_manual_query(raw_query)

        try:
            prediction = await lookup.lookup(query)
        except ClashRoyaleAPIError as exc:
            if exc.status_code == 404:
                await status_msg.edit_text("❌ Игрок с таким тегом не найден.")
            else:
                logger.error("CR API error: %s", exc)
                await status_msg.edit_text(
                    f"⚠️ Ошибка Clash Royale API ({exc.status_code}). Попробуй чуть позже."
                )
            return
        except Exception:
            logger.exception("Manual lookup failed")
            await status_msg.edit_text("⚠️ Не удалось выполнить поиск. Попробуй чуть позже.")
            return

        if prediction is None:
            await status_msg.edit_text(
                "❌ Игрок не найден.\n\n"
                "💡 <i>Официальный API Clash Royale лучше всего ищет по формату "
                "<code>Ник / Название клана</code> или точному <code>#ТЕГУ</code>.</i>",
                parse_mode="HTML",
            )
            return

        await db.increment_lookups(message.from_user.id)
        overlay_img = await render_overlay_deck_image(prediction, cr)
        hub.push_image(message.from_user.id, overlay_img)
        png_bytes = await render_deck_image(prediction, cr)
        photo = BufferedInputFile(png_bytes, filename="deck.png")
        await status_msg.delete()
        await message.answer_photo(
            photo=photo,
            caption=prediction.format_telegram_caption(),
            parse_mode="HTML",
        )

    @router.message(Command("deck"))
    async def cmd_deck(message: Message, command: CommandObject) -> None:
        raw = (command.args or "").strip()
        if not raw:
            await message.answer(
                "Укажи игрока после команды, например:\n"
                "• <code>/deck #2PP</code>\n"
                "• <code>/deck Никита / МойКлан</code>",
                parse_mode="HTML",
            )
            return
        await _handle_manual_lookup(message, raw)

    @router.message(F.photo)
    async def on_screenshot_photo(message: Message, bot: Bot) -> None:
        if not message.from_user or not message.photo:
            return
        wait = rate_limiter.check(message.from_user.id)
        if wait > 0:
            await message.answer(f"⏳ Подожди {wait} сек перед следующим запросом.")
            return

        status_msg = await message.answer("📸 Распознаю скриншот и ищу колоду...")

        try:
            largest = message.photo[-1]
            buf = BytesIO()
            await bot.download(largest, destination=buf)
            image_bytes = buf.getvalue()

            ocr_res = await ocr.extract_opponent(image_bytes)
            if not ocr_res.player_name and not ocr_res.clan_name:
                await status_msg.edit_text(
                    "❌ Не удалось прочитать ник и клан со скриншота.\n"
                    "Попробуй сделать скриншот в начале боя (где вверху видны ник и клан соперника) "
                    "или введи вручную: <code>Ник / Клан</code>.",
                    parse_mode="HTML",
                )
                return

            prediction = None
            for q in ocr_res.all_lookup_queries():
                prediction = await lookup.lookup(q)
                if prediction is not None:
                    break
            if prediction is None:
                seen_name = html.escape(ocr_res.player_name or "—")
                if ocr_res.is_clanless:
                    await status_msg.edit_text(
                        f"❌ Игрок <code>{seen_name}</code> без клана и пока не попал в нашу базу.\n\n"
                        "ℹ️ <i>Официальный Clash Royale API не умеет искать игроков без клана напрямую — "
                        "мы находим их через лидерборды и базу активных матчей, которая постоянно пополняется.</i>",
                        parse_mode="HTML",
                    )
                else:
                    seen_clan = html.escape(ocr_res.clan_name or "—")
                    await status_msg.edit_text(
                        f"❌ Игрок не найден по данным со скриншота.\n"
                        f"👀 Прочитано: <code>{seen_name}</code> | Клан: <code>{seen_clan}</code>\n\n"
                        "Если ник со сложными символами — напиши вручную <code>Ник / Клан</code> или <code>#ТЕГ</code>.",
                        parse_mode="HTML",
                    )
                return

            await db.increment_lookups(message.from_user.id)
            overlay_img = await render_overlay_deck_image(prediction, cr)
            hub.push_image(message.from_user.id, overlay_img)
            png_bytes = await render_deck_image(prediction, cr)
            photo = BufferedInputFile(png_bytes, filename="deck.png")
            await status_msg.delete()
            await message.answer_photo(
                photo=photo,
                caption=prediction.format_telegram_caption(),
                parse_mode="HTML",
            )
        except ClashRoyaleAPIError as exc:
            logger.error("CR API error on photo: %s", exc)
            await status_msg.edit_text(f"⚠️ Ошибка Clash Royale API ({exc.status_code}).")
        except ValueError as exc:
            await status_msg.edit_text(f"⚠️ {html.escape(str(exc))}", parse_mode="HTML")
        except Exception:
            logger.exception("Photo lookup failed")
            await status_msg.edit_text("⚠️ Не удалось обработать скриншот. Попробуй отправить другой.")

    @router.message(F.text & ~F.text.startswith("/"))
    async def on_plain_text(message: Message) -> None:
        text = (message.text or "").strip()
        if not text:
            return
        if is_player_tag(text) or "/" in text or "|" in text:
            await _handle_manual_lookup(message, text)
        else:
            await message.answer(
                "Отправь скриншот боя, <code>#ТЕГ</code> игрока или <code>Ник / Клан</code>.\n"
                "Или нажми /start для выбора режима.",
                parse_mode="HTML",
            )

    dp.include_router(router)
    return dp
