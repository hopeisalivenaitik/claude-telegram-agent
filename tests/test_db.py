import pytest

from agent.config import load_settings

TABLES = {"inbox", "timers", "memory", "conversation", "threads", "approvals", "usage"}


def test_migrate_creates_tables(conn):
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names


def test_load_settings_missing_raises(monkeypatch):
    for k in ["TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID", "ANTHROPIC_API_KEY"]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("agent.config.load_dotenv", lambda *a, **k: None)
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        load_settings()


def test_load_settings_reads_env(monkeypatch):
    monkeypatch.setattr("agent.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "99")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("DAILY_BUDGET_USD", "5")
    s = load_settings()
    assert s.owner_telegram_id == 99 and s.daily_budget_usd == 5.0 and s.github_token is None
