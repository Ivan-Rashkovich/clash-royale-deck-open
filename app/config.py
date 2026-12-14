"""Application configuration loaded from environment variables / .env file."""
from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram Bot
    telegram_bot_token: str = ""

    # Clash Royale API
    cr_api_token: str = ""
    cr_api_base_url: str = "https://api.clashroyale.com/v1"

    # HTTP API (for iPhone Shortcuts, Android overlay, PC hotkey client)
    api_host: str = "0.0.0.0"
    api_port: int = 8080
    public_base_url: str = ""

    # OCR settings
    ocr_provider: str = "rapidocr"  # rapidocr | vision_llm | hybrid
    vision_api_base_url: str = ""
    vision_api_key: str = ""
    vision_model: str = ""

    # Storage & limits
    database_path: Path = Path("data/bot.db")
    card_cache_dir: Path = Path("data/cards")
    rate_limit_seconds: float = 4.0
    log_level: str = "INFO"

    # Open-source metadata
    github_repo_url: str = "https://github.com/Ivan-Rashkovich/clash-royale-deck-open"


settings = Settings()
