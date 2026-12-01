"""Single worker: drains the inbox, runs each turn through Claude, delivers replies."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3

from agent import inbox, memory
from agent.claude_runner import ClaudeRunner, RunResult
from agent.prompts import build_context
from agent.tools import ToolContext

log = logging.getLogger(__name__)
TYPING_EVERY = 4.0


async def _with_typing(outbox, coro):
    async def pulse():
        while True:
            await asyncio.sleep(TYPING_EVERY)
            await outbox.typing()
    await outbox.typing()
    task = asyncio.create_task(pulse())
    try:
        return await coro
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _prompt(conn, ctx: ToolContext, rows) -> str:
    if rows[0]["kind"] == "agent_task":
        text = "[Scheduled task] " + json.loads(rows[0]["payload"])["text"]
    else:
        text = "\n\n".join(json.loads(r["payload"])["text"] for r in rows)
    header = build_context(ctx.settings, memory.get_memory(conn, "instructions"),
                           memory.get_memory(conn, "notes"), ctx.now())
    return f"{header}\n\n{text}"


async def _handle(conn, runner: ClaudeRunner, ctx: ToolContext, rows) -> RunResult | None:
    if rows[0]["kind"] not in ("user_message", "agent_task"):
        return None  # e.g. approval_decision events left by the older version; taps now go to the Approver
    return await runner.run_turn(ctx, memory.current_thread(conn), _prompt(conn, ctx, rows))


def _groups(rows):
    """Consecutive user_messages form one group; every other event stands alone."""
    groups = []
    for r in rows:
        if r["kind"] == "user_message" and groups and groups[-1][0]["kind"] == "user_message":
            groups[-1].append(r)
        else:
            groups.append([r])
    return groups


async def process_batch(conn: sqlite3.Connection, runner: ClaudeRunner, ctx: ToolContext, outbox) -> None:
    for group in _groups(inbox.claim_batch(conn)):
        ids = [r["id"] for r in group]
        try:
            result = await _with_typing(outbox, _handle(conn, runner, ctx, group))
            if result is not None and result.text:
                await outbox.send(result.text)
            inbox.mark_done(conn, ids)
        except Exception as e:
            log.exception("event group %s failed", ids)
            finals = [inbox.mark_failed_attempt(conn, i, str(e)) for i in ids]
            if any(finals):
                with contextlib.suppress(Exception):
                    await outbox.send(f"⚠️ That failed: {e}")


async def worker_loop(conn, runner, ctx, outbox, wake: asyncio.Event) -> None:
    while True:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(wake.wait(), timeout=5.0)
        wake.clear()
        try:
            await process_batch(conn, runner, ctx, outbox)
        except Exception:
            log.exception("worker batch crashed")
