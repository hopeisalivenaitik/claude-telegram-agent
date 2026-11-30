"""Single worker: drains the inbox, runs the agent, delivers replies."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3

from agent import approvals, inbox, memory
from agent.llm import AgentLoop, RunResult
from agent.tools import ToolContext

log = logging.getLogger(__name__)
AUTO_REJECT = "User sent a new message instead of approving; not performed."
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


async def _deliver(conn, loop, outbox, result: RunResult) -> None:
    if result.text:
        await outbox.send(result.text)
    if result.status == "awaiting_approval" and result.approval_id:
        row = approvals.get(conn, result.approval_id)
        tool = loop.registry.get(row["tool_name"])
        inp = json.loads(row["tool_input"])
        desc = tool.describe(inp) if tool and tool.describe else f"{row['tool_name']}: {inp}"
        mid = await outbox.send_approval_card(result.approval_id, desc)
        approvals.set_message_id(conn, result.approval_id, mid)


def _append_user_turn(conn, thread_id: int, text: str) -> None:
    pending = approvals.pending_for_thread(conn, thread_id)
    if pending is None:
        memory.append_message(conn, thread_id, "user", text)
        return
    approvals.resolve(conn, pending["id"], "rejected")
    content = json.loads(pending["other_results"]) + [
        {"type": "tool_result", "tool_use_id": pending["tool_use_id"], "content": AUTO_REJECT},
        {"type": "text", "text": text},
    ]
    memory.append_message(conn, thread_id, "user", content)


async def _handle(conn, loop: AgentLoop, ctx: ToolContext, rows) -> RunResult | None:
    kind = rows[0]["kind"]
    if kind == "approval_decision":
        p = json.loads(rows[0]["payload"])
        approved = p.get("approved")
        status = "approved" if approved else ("rejected" if approved is False else "expired")
        if not approvals.resolve(conn, p["approval_id"], status):
            return None  # already decided / stale
        return await loop.resume_after_approval(ctx, approvals.get(conn, p["approval_id"]), approved)

    thread_id = memory.current_thread(conn)
    fresh = [r for r in rows if r["attempts"] == 0]  # retries were appended on the first attempt
    if fresh:
        if kind == "agent_task":
            text = "[Scheduled task] " + json.loads(fresh[0]["payload"])["text"]
        else:
            text = "\n\n".join(json.loads(r["payload"])["text"] for r in fresh)
        _append_user_turn(conn, thread_id, text)
    return await loop.run(ctx, thread_id)


def _groups(rows):
    """Consecutive user_messages form one group; every other event stands alone."""
    groups = []
    for r in rows:
        if r["kind"] == "user_message" and groups and groups[-1][0]["kind"] == "user_message":
            groups[-1].append(r)
        else:
            groups.append([r])
    return groups


async def process_batch(conn: sqlite3.Connection, loop: AgentLoop, ctx: ToolContext, outbox) -> None:
    for group in _groups(inbox.claim_batch(conn)):
        ids = [r["id"] for r in group]
        try:
            result = await _with_typing(outbox, _handle(conn, loop, ctx, group))
            if result is not None:
                await _deliver(conn, loop, outbox, result)
            inbox.mark_done(conn, ids)
        except Exception as e:
            log.exception("event group %s failed", ids)
            finals = [inbox.mark_failed_attempt(conn, i, str(e)) for i in ids]
            if any(finals):
                with contextlib.suppress(Exception):
                    await outbox.send(f"⚠️ That failed: {e}")


async def worker_loop(conn, loop, ctx, outbox, wake: asyncio.Event) -> None:
    while True:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(wake.wait(), timeout=5.0)
        wake.clear()
        try:
            await process_batch(conn, loop, ctx, outbox)
        except Exception:
            log.exception("worker batch crashed")
