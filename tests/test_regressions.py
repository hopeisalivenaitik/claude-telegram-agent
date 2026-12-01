"""Regression tests kept from the final review (card previews, instructions, edited messages)."""
from datetime import datetime, timezone

import pytest

from agent import memory
from agent.tools import Registry, ToolContext

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW)


def test_code_change_card_previews_content_and_flags_workflows():
    from agent.tools.github_tools import github_tools
    tool = next(t for t in github_tools() if t.name == "gh_propose_code_change")
    body = "\n".join(f"line {i}" for i in range(100))
    card = tool.describe({"repo": "me/app", "branch_slug": "x", "title": "T", "body": "", "base": None,
                          "files": [{"path": ".github/workflows/ci.yml", "content": "on: push\n"},
                                    {"path": "a.py", "content": body}]})
    assert "on: push" in card and "line 0" in card
    assert "more lines" in card
    assert "⚠️" in card and "workflow" in card.lower()


def test_long_issue_body_marked_truncated():
    from agent.tools.github_tools import github_tools
    tool = next(t for t in github_tools() if t.name == "gh_create_issue")
    card = tool.describe({"repo": "me/app", "title": "T", "body": "x" * 3000})
    assert "(truncated)" in card


# ---- I6: standing instructions can be set ----

async def test_instruction_tools(ctx):
    from agent.tools.memory_tools import memory_tools
    reg = Registry(memory_tools())
    await reg.get("add_instruction").handler(ctx, {"instruction": "Always answer in English"})
    assert "Always answer in English" in memory.get_memory(ctx.conn, "instructions")
    await reg.get("remove_instruction").handler(ctx, {"fragment": "English"})
    assert memory.get_memory(ctx.conn, "instructions") == ""


# ---- M1 (regraded Important): edited messages don't re-run ----

def test_edited_message_ignored(conn, settings):
    import asyncio
    from telegram import Chat, Message, Update, User
    from telegram.ext import MessageHandler

    from agent.telegram_io import build_application
    app = build_application(settings, conn, asyncio.Event())
    h = next(h for h in app.handlers[0] if isinstance(h, MessageHandler))
    m = Message(1, datetime.now(), Chat(42, "private"), from_user=User(42, "x", False), text="fixed typo")
    assert not h.check_update(Update(2, edited_message=m))
    assert h.check_update(Update(3, message=m))
