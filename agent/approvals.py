"""Pending approvals for gated (write) tool calls."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from agent.util import iso, parse_iso


def create_approval(conn: sqlite3.Connection, *, thread_id: int, tool_use_id: str, tool_name: str,
                    tool_input: dict, other_results: list, now: datetime, ttl_hours: int = 24) -> int:
    return conn.execute(
        "INSERT INTO approvals(thread_id, tool_use_id, tool_name, tool_input, other_results, created_at, expires_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (thread_id, tool_use_id, tool_name, json.dumps(tool_input), json.dumps(other_results),
         iso(now), iso(now + timedelta(hours=ttl_hours))),
    ).lastrowid


def get(conn: sqlite3.Connection, id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM approvals WHERE id=?", (id,)).fetchone()


def pending_for_thread(conn: sqlite3.Connection, thread_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM approvals WHERE thread_id=? AND status='pending' ORDER BY id DESC LIMIT 1", (thread_id,)
    ).fetchone()


def resolve(conn: sqlite3.Connection, id: int, status: str) -> bool:
    assert status in ("approved", "rejected", "expired")
    return conn.execute("UPDATE approvals SET status=? WHERE id=? AND status='pending'", (status, id)).rowcount == 1


def expired(conn: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    rows = conn.execute("SELECT * FROM approvals WHERE status='pending'").fetchall()
    return [r for r in rows if parse_iso(r["expires_at"]) < now]


def set_message_id(conn: sqlite3.Connection, id: int, message_id: int) -> None:
    conn.execute("UPDATE approvals SET telegram_message_id=? WHERE id=?", (message_id, id))
