import subprocess

import pytest

from agent import config
from agent.config import load_settings

TABLES = {"inbox", "timers", "memory", "conversation", "threads", "approvals"}


def test_migrate_creates_tables(conn):
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(threads)")}
    assert "session_id" in cols


def test_migrate_adds_session_column_to_old_db(tmp_path):
    import sqlite3

    from agent.db import connect
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE threads(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL)")
    old.commit()
    old.close()
    c = connect(path)
    assert "session_id" in {r["name"] for r in c.execute("PRAGMA table_info(threads)")}
    c.close()


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr("agent.config.load_dotenv", lambda *a, **k: None)
    for k in ["TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "CLAUDE_MODEL"]:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_load_settings_missing_raises(env):
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        load_settings()


def test_no_anthropic_key_needed_and_gh_token_fallback(env):
    env.setenv("TELEGRAM_BOT_TOKEN", "tok")
    env.setenv("OWNER_TELEGRAM_ID", "99")
    env.setattr(config, "_gh_cli_token", lambda: "gho_fromcli")
    s = load_settings()
    assert s.owner_telegram_id == 99 and s.github_token == "gho_fromcli" and s.model == "opus"


def test_github_token_env_wins_over_cli(env):
    env.setenv("TELEGRAM_BOT_TOKEN", "tok")
    env.setenv("OWNER_TELEGRAM_ID", "99")
    env.setenv("GITHUB_TOKEN", "pat")
    env.setattr(config, "_gh_cli_token", lambda: "gho_fromcli")
    assert load_settings().github_token == "pat"


def test_gh_cli_token_handles_missing_gh(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("gh")
    monkeypatch.setattr(subprocess, "run", boom)
    assert config._gh_cli_token() is None


def test_gh_cli_token_reads_stdout(monkeypatch):
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="gho_abc\n", stderr=""))
    assert config._gh_cli_token() == "gho_abc"
