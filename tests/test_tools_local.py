from datetime import datetime, timezone

import pytest

from agent import memory, timers
from agent.tools import Registry, ToolContext
from agent.tools.memory_tools import memory_tools
from agent.tools.reminders import reminder_tools

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW, github=None)


@pytest.fixture
def reg():
    return Registry(reminder_tools() + memory_tools())


async def test_create_reminder_tool_returns_confirmation(ctx, reg):
    out = await reg.get("create_reminder").handler(ctx, {"when": "2026-12-01T09:00", "text": "renew domain", "rrule": None})
    rows = timers.list_active(ctx.conn)
    assert len(rows) == 1 and f"#{rows[0]['id']}" in out
    assert "2026-12-01 09:00" in out and "renew domain" in out


async def test_create_reminder_past_returns_error(ctx, reg):
    out = await reg.get("create_reminder").handler(ctx, {"when": "2026-11-29T09:00", "text": "x", "rrule": None})
    assert out.startswith("Error:")


async def test_list_and_cancel(ctx, reg):
    await reg.get("create_reminder").handler(ctx, {"when": "2026-12-01T09:00", "text": "a", "rrule": "FREQ=DAILY"})
    listing = await reg.get("list_reminders").handler(ctx, {})
    assert "a" in listing and "repeats" in listing
    tid = timers.list_active(ctx.conn)[0]["id"]
    assert "Cancelled" in await reg.get("cancel_reminder").handler(ctx, {"reminder_id": tid})
    assert (await reg.get("list_reminders").handler(ctx, {})) == "No active reminders."
    assert (await reg.get("cancel_reminder").handler(ctx, {"reminder_id": tid})).startswith("Error:")


def test_api_definitions_include_server_tools_and_strict(reg):
    defs = reg.api_definitions()
    types = [d.get("type") for d in defs]
    assert "web_search_20260209" in types and "web_fetch_20260209" in types
    custom = [d for d in defs if "input_schema" in d]
    assert custom and all(d["strict"] is True for d in custom)
    for d in custom:
        s = d["input_schema"]
        assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])


async def test_remember_then_forget(ctx, reg):
    await reg.get("remember").handler(ctx, {"note": "likes tea"})
    assert "likes tea" in memory.get_memory(ctx.conn, "notes")
    out = await reg.get("forget").handler(ctx, {"fragment": "tea"})
    assert "1" in out and memory.get_memory(ctx.conn, "notes") == ""


def test_registry_get_unknown(reg):
    assert reg.get("nope") is None
