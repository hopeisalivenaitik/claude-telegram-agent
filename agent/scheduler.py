"""Scheduler: fires due timers and expires stale approvals."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime

from agent import approvals, inbox, timers
from agent.util import utcnow

log = logging.getLogger(__name__)
TICK_SECONDS = 15


async def tick(conn: sqlite3.Connection, outbox, wake, now: datetime) -> None:
    for row in timers.due(conn, now):
        if row["action"] == "reminder":
            try:
                await outbox.send("⏰ " + ("(late) " if timers.is_late(row, now) else "") + row["text"])
            except Exception:
                log.exception("reminder %s send failed; will retry next tick", row["id"])
                continue
        else:  # agent_task
            inbox.enqueue(conn, "agent_task", {"text": row["text"], "timer_id": row["id"]},
                          f"timer:{row['id']}:{row['fire_at']}")
            wake.set()
        timers.complete_fire(conn, row, now)

    for ap in approvals.expired(conn, now):
        if inbox.enqueue(conn, "approval_decision", {"approval_id": ap["id"], "approved": None}, f"ap-exp:{ap['id']}"):
            wake.set()


async def scheduler_loop(conn, outbox, wake) -> None:
    while True:
        try:
            await tick(conn, outbox, wake, utcnow())
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(TICK_SECONDS)
