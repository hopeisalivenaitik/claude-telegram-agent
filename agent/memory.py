"""Long-term memory (instructions/notes) and conversation threads (one Claude Code session each)."""
from __future__ import annotations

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


def append_note(conn: sqlite3.Connection, note: str, key: str = "notes") -> None:
    existing = get_memory(conn, key)
    line = f"- {note.strip()}"
    set_memory(conn, key, f"{existing}\n{line}" if existing else line)


def remove_note(conn: sqlite3.Connection, fragment: str, key: str = "notes") -> int:
    lines = get_memory(conn, key).splitlines()
    keep = [ln for ln in lines if fragment.lower() not in ln.lower()]
    set_memory(conn, key, "\n".join(keep))
    return len(lines) - len(keep)


def current_thread(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM threads ORDER BY id DESC LIMIT 1").fetchone()
    return row["id"] if row else new_thread(conn)


def new_thread(conn: sqlite3.Connection) -> int:
    return conn.execute("INSERT INTO threads(created_at) VALUES (?)", (iso(utcnow()),)).lastrowid


def get_session(conn: sqlite3.Connection, thread_id: int) -> str | None:
    """The Claude Code session that holds this thread's conversation (None until the first reply)."""
    row = conn.execute("SELECT session_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    return row["session_id"] if row else None


def set_session(conn: sqlite3.Connection, thread_id: int, session_id: str) -> None:
    conn.execute("UPDATE threads SET session_id=? WHERE id=?", (session_id, thread_id))
