from __future__ import annotations

from zoneinfo import ZoneInfo

from agent import timers
from agent.tools import Tool, ToolContext, schema
from agent.util import parse_iso


def _local(ctx: ToolContext, iso_s: str) -> str:
    return parse_iso(iso_s).astimezone(ZoneInfo(ctx.settings.owner_timezone)).strftime("%Y-%m-%d %H:%M %Z")


async def create_reminder(ctx: ToolContext, inp: dict) -> str:
    tz = ctx.settings.owner_timezone
    try:
        when = timers.parse_when(inp["when"], tz, ctx.now())
        tid = timers.create_timer(ctx.conn, when_utc=when, text=inp["text"], tz=tz, rrule=inp.get("rrule") or None)
    except ValueError as e:
        return f"Error: {e}"
    rep = f", repeats {inp['rrule']}" if inp.get("rrule") else ""
    return f"Reminder #{tid} set for {_local(ctx, when.isoformat())}{rep}: {inp['text']}"


async def list_reminders(ctx: ToolContext, inp: dict) -> str:
    rows = [r for r in timers.list_active(ctx.conn) if r["action"] == "reminder"]
    if not rows:
        return "No active reminders."
    return "\n".join(
        f"#{r['id']} {_local(ctx, r['fire_at'])}: {r['text']}" + (f" (repeats {r['rrule']})" if r["rrule"] else "")
        for r in rows)


async def cancel_reminder(ctx: ToolContext, inp: dict) -> str:
    rid = inp["reminder_id"]
    return f"Cancelled reminder #{rid}." if timers.cancel(ctx.conn, rid) else f"Error: no active reminder #{rid}."


def reminder_tools() -> list[Tool]:
    return [
        Tool("create_reminder",
             "Schedule a Telegram reminder for the owner. `when` is an ISO 8601 local datetime in the owner's "
             "timezone (e.g. 2026-12-01T09:00). `rrule` is an optional RFC 5545 rule for repeats "
             "(e.g. FREQ=WEEKLY;BYDAY=MO) or null for one-off.",
             schema(when={"type": "string"}, text={"type": "string"}, rrule={"type": ["string", "null"]}),
             create_reminder),
        Tool("list_reminders", "List the owner's active reminders.", schema(), list_reminders),
        Tool("cancel_reminder", "Cancel an active reminder by its number.",
             schema(reminder_id={"type": "integer"}), cancel_reminder),
    ]
