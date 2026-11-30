"""Single worker: drains the inbox, runs the agent, delivers replies."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3

from agent import approvals, inbox, memory
from agent.llm import INTERRUPTED, AgentLoop, RunResult, unanswered_tool_uses
from agent.prompts import build_context
from agent.tools import ToolContext

log = logging.getLogger(__name__)
AUTO_REJECT = "User sent a new message instead of approving; not performed."
TYPING_EVERY = 4.0
ROLLOVER_MESSAGES = 200  # start a fresh thread (at a user-turn boundary) once a thread gets this long

CARD_LABELS = {
    "approved": "✅ Approved — running it.",
    "rejected": "❌ Rejected — not performed.",
    "expired": "⌛ Expired after 24h — not performed.",
    "auto": "↩️ Skipped — you sent a new message instead.",
}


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


def _describe(loop, row) -> str:
    tool = loop.registry.get(row["tool_name"])
    inp = json.loads(row["tool_input"])
    return tool.describe(inp) if tool and tool.describe else f"{row['tool_name']}: {inp}"


async def _edit_card(loop, outbox, row, label_key: str) -> None:
    if row is None or not row["telegram_message_id"]:
        return
    with contextlib.suppress(Exception):  # cosmetic; never fail the event over it
        await outbox.edit_card(row["telegram_message_id"],
                               f"Approval needed:\n\n{_describe(loop, row)}\n\n{CARD_LABELS[label_key]}")


async def _deliver(conn, loop, outbox, result: RunResult) -> None:
    if result.text:
        await outbox.send(result.text)
    if result.status == "awaiting_approval" and result.approval_id:
        row = approvals.get(conn, result.approval_id)
        mid = await outbox.send_approval_card(result.approval_id, _describe(loop, row))
        approvals.set_message_id(conn, result.approval_id, mid)


def _append_user_turn(conn, ctx: ToolContext, thread_id: int, text: str) -> list:
    """Append a user turn so every earlier tool_use stays answered exactly once, followed by the
    per-turn context as a mid-conversation system message. Returns approvals that were auto-rejected."""
    # Fold an unanswered tail (e.g. a turn whose run failed for good) into this turn, keeping its tool
    # results, so roles stay valid (a system message must be followed by an assistant turn).
    carried_results, carried_text = [], []
    for m in memory.pop_trailing_non_assistant(conn, thread_id):
        if m["role"] != "user":
            continue  # stale context notes are replaced by a fresh one below
        if isinstance(m["content"], str):
            carried_text.append({"type": "text", "text": m["content"]})
        else:
            for b in m["content"]:
                (carried_results if b.get("type") == "tool_result" else carried_text).append(b)
    history = memory.load_history(conn, thread_id)
    answered = {b["tool_use_id"] for b in carried_results}
    dangling = [i for i in unanswered_tool_uses(history) if i not in answered]
    pending = approvals.pending_for_thread(conn, thread_id)
    rejected, results = [], []
    if pending is not None and pending["tool_use_id"] in dangling:
        approvals.resolve(conn, pending["id"], "rejected")
        rejected.append(approvals.get(conn, pending["id"]))
        results = json.loads(pending["other_results"]) + [
            {"type": "tool_result", "tool_use_id": pending["tool_use_id"], "content": AUTO_REJECT}]
    answered |= {r["tool_use_id"] for r in results}
    results += [{"type": "tool_result", "tool_use_id": i, "content": INTERRUPTED, "is_error": True}
                for i in dangling if i not in answered]
    blocks = carried_results + results + carried_text  # tool_result blocks must come first
    content = blocks + [{"type": "text", "text": text}] if blocks else text
    memory.append_message(conn, thread_id, "user", content)
    memory.append_message(conn, thread_id, "system", build_context(
        ctx.settings, memory.get_memory(conn, "instructions"), memory.get_memory(conn, "notes"), ctx.now()))
    return rejected


async def _handle(conn, loop: AgentLoop, ctx: ToolContext, rows, outbox) -> RunResult | None:
    kind = rows[0]["kind"]
    if kind == "approval_decision":
        p = json.loads(rows[0]["payload"])
        approved = p.get("approved")
        status = "approved" if approved else ("rejected" if approved is False else "expired")
        row = approvals.get(conn, p["approval_id"])
        if row is None:
            return None
        if approvals.resolve(conn, row["id"], status):
            await _edit_card(loop, outbox, row, status)
            return await loop.resume_after_approval(ctx, approvals.get(conn, row["id"]), approved)
        if rows[0]["attempts"] > 0 and row["status"] == status:
            return await loop.run(ctx, row["thread_id"])  # retry: decision already applied, finish the reply
        if approved is None:
            return None  # expiry raced with a real decision
        return RunResult(f"That approval is no longer pending (it was {row['status']}).", "done")

    thread_id = memory.current_thread(conn)
    fresh = [r for r in rows if not r["appended"]]  # retries / requeues were appended already
    if fresh:
        if (memory.message_count(conn, thread_id) >= ROLLOVER_MESSAGES
                and approvals.pending_for_thread(conn, thread_id) is None):
            thread_id = memory.new_thread(conn)
        if kind == "agent_task":
            text = "[Scheduled task] " + json.loads(fresh[0]["payload"])["text"]
        else:
            text = "\n\n".join(json.loads(r["payload"])["text"] for r in fresh)
        conn.execute("BEGIN IMMEDIATE")
        try:
            rejected = _append_user_turn(conn, ctx, thread_id, text)
            inbox.mark_appended(conn, [r["id"] for r in fresh])
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        for r in rejected:
            await _edit_card(loop, outbox, r, "auto")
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
            result = await _with_typing(outbox, _handle(conn, loop, ctx, group, outbox))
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
