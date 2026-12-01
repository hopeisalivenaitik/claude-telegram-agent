"""Approval cards for gated (write) tools: send a ✅/❌ card and wait for the owner's tap.

The agent run is paused inside Claude Code's permission callback while it waits, so taps are delivered
straight to `decide()` from the Telegram handler (not through the inbox, which the busy worker drains).
A new message from the owner skips the pending card; no tap within the timeout expires it.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3

from agent import approvals
from agent.tools import Tool
from agent.util import utcnow

log = logging.getLogger(__name__)

CARD_LABELS = {
    "approved": "✅ Approved — running it.",
    "rejected": "❌ Rejected — not performed.",
    "expired": "⌛ Expired — not performed.",
    "auto": "↩️ Skipped — you sent a new message instead.",
}
DB_STATUS = {"approved": "approved", "rejected": "rejected", "expired": "expired", "auto": "rejected"}


def describe(tool: Tool, inp: dict) -> str:
    return tool.describe(inp) if tool.describe else f"{tool.name}: {inp}"


class Approver:
    def __init__(self, conn: sqlite3.Connection, outbox=None, timeout_s: float = 1800):
        self.conn, self.outbox, self.timeout_s = conn, outbox, timeout_s
        self._waiting: dict[int, asyncio.Future] = {}

    def pending_ids(self) -> list[int]:
        return [aid for aid, f in self._waiting.items() if not f.done()]

    def decide(self, approval_id: int, approved: bool) -> bool:
        """Owner tapped a card. False if that card is no longer waiting."""
        fut = self._waiting.get(approval_id)
        if fut is None or fut.done():
            return False
        fut.set_result("approved" if approved else "rejected")
        return True

    def cancel_pending(self) -> int:
        """Owner sent a new message instead of tapping: skip every waiting card."""
        n = 0
        for fut in self._waiting.values():
            if not fut.done():
                fut.set_result("auto")
                n += 1
        return n

    async def request(self, thread_id: int, tool_use_id: str, tool: Tool, inp: dict) -> str:
        """Send a card and wait. Returns approved | rejected | expired | auto."""
        aid = approvals.create_approval(self.conn, thread_id=thread_id, tool_use_id=tool_use_id or "",
                                        tool_name=tool.name, tool_input=inp, other_results=[], now=utcnow())
        text = describe(tool, inp)
        fut = asyncio.get_running_loop().create_future()
        self._waiting[aid] = fut
        try:
            mid = await self.outbox.send_approval_card(aid, text)
            approvals.set_message_id(self.conn, aid, mid)
            try:
                status = await asyncio.wait_for(asyncio.shield(fut), timeout=self.timeout_s)
            except asyncio.TimeoutError:
                status = "expired"
        except BaseException:
            approvals.resolve(self.conn, aid, "expired")
            raise
        finally:
            self._waiting.pop(aid, None)
        approvals.resolve(self.conn, aid, DB_STATUS[status])
        with contextlib.suppress(Exception):  # cosmetic; never fail the run over it
            await self.outbox.edit_card(mid, f"Approval needed:\n\n{text}\n\n{CARD_LABELS[status]}")
        return status
