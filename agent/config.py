"""Settings loaded from environment / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    telegram_token: str
    owner_telegram_id: int
    anthropic_api_key: str
    github_token: str | None = None
    owner_timezone: str = "UTC"
    db_path: str = "data/agent.db"
    daily_budget_usd: float = 3.0
    model: str = "claude-opus-5-5"
    history_messages: int = 40


REQUIRED = ("TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID", "ANTHROPIC_API_KEY")


def load_settings() -> Settings:
    load_dotenv()
    missing = [k for k in REQUIRED if not os.environ.get(k)]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")
    return Settings(
        telegram_token=os.environ["TELEGRAM_BOT_TOKEN"],
        owner_telegram_id=int(os.environ["OWNER_TELEGRAM_ID"]),
        anthropic_api_key=os.environ["ANTHROPIC_API_KEY"],
        github_token=os.environ.get("GITHUB_TOKEN") or None,
        owner_timezone=os.environ.get("OWNER_TIMEZONE", "UTC"),
        db_path=os.environ.get("DB_PATH", "data/agent.db"),
        daily_budget_usd=float(os.environ.get("DAILY_BUDGET_USD", "3.0")),
    )
