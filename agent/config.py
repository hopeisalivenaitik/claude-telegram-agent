"""Settings loaded from environment / .env.

Claude runs through the Claude Code CLI login (no API key): either the login stored by `claude` /login on
this machine, or CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) on a server. GitHub uses GITHUB_TOKEN
if set, otherwise the token from `gh auth login`.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    telegram_token: str
    owner_telegram_id: int
    github_token: str | None = None
    owner_timezone: str = "UTC"
    db_path: str = "data/agent.db"
    model: str = "opus"
    approval_timeout_minutes: int = 30


REQUIRED = ("TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID")


def _gh_cli_token() -> str | None:
    """Token from the GitHub CLI login (`gh auth login`), or None if gh is missing / logged out."""
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    token = (out.stdout or "").strip()
    return token if out.returncode == 0 and token else None


def load_settings() -> Settings:
    load_dotenv()
    missing = [k for k in REQUIRED if not os.environ.get(k)]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")
    return Settings(
        telegram_token=os.environ["TELEGRAM_BOT_TOKEN"],
        owner_telegram_id=int(os.environ["OWNER_TELEGRAM_ID"]),
        github_token=os.environ.get("GITHUB_TOKEN") or _gh_cli_token(),
        owner_timezone=os.environ.get("OWNER_TIMEZONE", "UTC"),
        db_path=os.environ.get("DB_PATH", "data/agent.db"),
        model=os.environ.get("CLAUDE_MODEL", "opus"),
        approval_timeout_minutes=int(os.environ.get("APPROVAL_TIMEOUT_MINUTES", "30")),
    )
