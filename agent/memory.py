"""Long-term memory (instructions/notes) and the conversation store."""
from __future__ import annotations

import json
import sqlite3

from agent.util import iso, utcnow


def get_memory(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM memory WHERE key=?", (key,)).fetchone()
    return row["value"] if row else ""


def set_memory(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO memory(key, value, updated_at) VALUES (?,?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, iso(utcnow())),
    )


def append_note(conn: sqlite3.Connection, note: str) -> None:
    existing = get_memory(conn, "notes")
    line = f"- {note.strip()}"
    set_memory(conn, "notes", f"{existing}\n{line}" if existing else line)


def remove_note(conn: sqlite3.Connection, fragment: str) -> int:
    lines = get_memory(conn, "notes").splitlines()
    keep = [l for l in lines if fragment.lower() not in l.lower()]
    set_memory(conn, "notes", "\n".join(keep))
    return len(lines) - len(keep)


def current_thread(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM threads ORDER BY id DESC LIMIT 1").fetchone()
    return row["id"] if row else new_thread(conn)


def new_thread(conn: sqlite3.Connection) -> int:
    return conn.execute("INSERT INTO threads(created_at) VALUES (?)", (iso(utcnow()),)).lastrowid


def append_message(conn: sqlite3.Connection, thread_id: int, role: str, content: list | str) -> None:
    conn.execute(
        "INSERT INTO conversation(thread_id, role, content, created_at) VALUES (?,?,?,?)",
        (thread_id, role, json.dumps(content), iso(utcnow())),
    )


def _is_clean_user_turn(msg: dict) -> bool:
    if msg["role"] != "user":
        return False
    c = msg["content"]
    return isinstance(c, str) or not any(b.get("type") == "tool_result" for b in c)


def load_history(conn: sqlite3.Connection, thread_id: int, limit: int) -> list[dict]:
    rows = conn.execute(
        "SELECT role, content FROM conversation WHERE thread_id=? ORDER BY id DESC LIMIT ?", (thread_id, limit)
    ).fetchall()
    msgs = [{"role": r["role"], "content": json.loads(r["content"])} for r in reversed(rows)]
    while msgs and not _is_clean_user_turn(msgs[0]):
        msgs.pop(0)
    return msgs
