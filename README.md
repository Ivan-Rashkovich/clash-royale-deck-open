# ⚔️ Clash Royale Deck Open

Бесплатный open-source Telegram-бот и HTTP API от Никиты для быстрого просмотра актуальной колоды соперника в Clash Royale через официальный Clash Royale API.

Создан как открытая и бесплатная альтернатива платным ботам.

## Возможности
- **Нативное iOS-приложение (`CR Deck Open`, Swift/SwiftUI):** настоящее плавающее окошко PiP (`AVPictureInPictureController` + `AVSampleBufferDisplayLayer`) поверх Clash Royale **с сохранением звука игры** + опциональный авто-скан экрана через `ReplayKit` (`CRDeckOpen-Full.ipa` и облегчённая `CRDeckOpen-Lite.ipa`, собираются бесплатно в GitHub Actions).
- **Режим Telegram без установки приложений (iOS Shortcuts):** скриншот в памяти → уведомление с колодой прямо поверх Clash Royale за 1–2 секунды.
- **Поддержка Android и ПК (эмуляторы):** единый HTTP API (`POST /api/v1/lookup` + SSE `/api/v1/client/events`) + готовый ПК-скрипт `clients/pc_hotkey.py`.
- **Локальный бесплатный OCR (`RapidOCR` PP-OCRv5 ONNX):** 6 языков (латиница, кириллица, CJK, корейский, арабский), \$0 на инференс + опциональный fallback на Vision LLM.
- **Умный поиск сложных / CJK ников:** NFKC-нормализация Unicode, двухволновой поиск через клан (`limit=200`) + локальная база игроков.
- **Красивый рендер колоды (`Pillow`):** 8 карт + башенный юнит + рамки `EVO` / `HERO` + средний эликсир + статистика.

## Сборка iOS-приложения (`.ipa`) без MacBook
В репозитории настроен бесплатный GitHub Actions workflow (`.github/workflows/build-ios.yml`), который на облачном `macos-15` собирает два файла:
- `CRDeckOpen-Full.ipa` — плавающее окошко PiP + авто-скан экрана (`ReplayKit`).
- `CRDeckOpen-Lite.ipa` — только плавающее окошко PiP (1 App ID, гарантированно ставится через Sideloadly на бесплатный Apple ID).

После пуша в GitHub открой вкладку **Actions → Build iOS IPA (CR Deck Open)** и скачай архив `CRDeckOpen-iOS-IPAs`. Установить `.ipa` на iPhone можно через ПК (**Sideloadly / SideStore**) или через сертификат (**ESign / Scarlet / TrollStore**).

## Быстрый старт (локально)

1. Установи Python 3.11+ и создай виртуальное окружение:
   ```bash
   python -m venv .venv
   # Windows:
   .venv\Scripts\activate
   # Linux/macOS:
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. Скопируй `.env.example` в `.env` и заполни:
   - `TELEGRAM_BOT_TOKEN` (из `@BotFather`)
   - `CR_API_TOKEN` (с [developer.clashroyale.com](https://developer.clashroyale.com/), привязанный к твоему статическому IPv4)
3. Проверь подключение к обоим API:
   ```bash
   python scripts/check_env.py
   ```
4. Запусти бота и HTTP API:
   ```bash
   python -m app.main
   ```

## Запуск на Linux-сервере / VPS (Docker)

```bash
cp .env.example .env
# Заполни TELEGRAM_BOT_TOKEN, CR_API_TOKEN и PUBLIC_BASE_URL
docker compose up -d --build
```

## Дисклеймер
Неофициальный open-source проект. Использует исключительно официальный публичный Clash Royale API и не связан с Supercell. Распространяется под лицензией [MIT](LICENSE).
