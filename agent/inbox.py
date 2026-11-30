"""Durable event inbox: every trigger lands here; a single worker drains it."""
from __future__ import annotations

import json
import sqlite3

from agent.util import iso, utcnow


def enqueue(conn: sqlite3.Connection, kind: str, payload: dict, source_id: str) -> int | None:
    cur = conn.execute(
        "INSERT OR IGNORE INTO inbox(kind, source_id, payload, created_at) VALUES (?,?,?,?)",
        (kind, source_id, json.dumps(payload), iso(utcnow())),
    )
    return cur.lastrowid if cur.rowcount else None


def claim_batch(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute("SELECT * FROM inbox WHERE status='pending' ORDER BY id").fetchall()
        if rows:
            conn.executemany("UPDATE inbox SET status='processing' WHERE id=?", [(r["id"],) for r in rows])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return rows


def mark_appended(conn: sqlite3.Connection, ids: list[int]) -> None:
    conn.executemany("UPDATE inbox SET appended=1 WHERE id=?", [(i,) for i in ids])


def mark_done(conn: sqlite3.Connection, ids: list[int]) -> None:
    conn.executemany("UPDATE inbox SET status='done' WHERE id=?", [(i,) for i in ids])


def mark_failed_attempt(conn: sqlite3.Connection, id: int, error: str, max_attempts: int = 3) -> bool:
    row = conn.execute("SELECT attempts FROM inbox WHERE id=?", (id,)).fetchone()
    attempts = row["attempts"] + 1
    final = attempts >= max_attempts
    conn.execute(
        "UPDATE inbox SET attempts=?, error=?, status=? WHERE id=?",
        (attempts, error, "failed" if final else "pending", id),
    )
    return final


def requeue_stale(conn: sqlite3.Connection) -> int:
    return conn.execute("UPDATE inbox SET status='pending' WHERE status='processing'").rowcount
