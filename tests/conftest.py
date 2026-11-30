import pytest

from agent.config import Settings
from agent.db import connect


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def settings():
    return Settings(
        telegram_token="t",
        owner_telegram_id=42,
        anthropic_api_key="k",
        github_token="g",
        owner_timezone="Asia/Kolkata",
        db_path=":memory:",
    )
