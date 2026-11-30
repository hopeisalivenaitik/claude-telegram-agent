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


def message_count(conn: sqlite3.Connection, thread_id: int) -> int:
    return conn.execute("SELECT COUNT(*) n FROM conversation WHERE thread_id=?", (thread_id,)).fetchone()["n"]


def append_message(conn: sqlite3.Connection, thread_id: int, role: str, content: list | str) -> None:
    conn.execute(
        "INSERT INTO conversation(thread_id, role, content, created_at) VALUES (?,?,?,?)",
        (thread_id, role, json.dumps(content), iso(utcnow())),
    )


def pop_trailing_non_assistant(conn: sqlite3.Connection, thread_id: int) -> list[dict]:
    """Remove and return the messages after the last assistant message (an unanswered tail).
    Safe for thinking-block binding: no assistant (thinking) content follows them."""
    last = conn.execute("SELECT MAX(id) m FROM conversation WHERE thread_id=? AND role='assistant'",
                        (thread_id,)).fetchone()["m"] or 0
    rows = conn.execute("SELECT id, role, content FROM conversation WHERE thread_id=? AND id>? ORDER BY id",
                        (thread_id, last)).fetchall()
    conn.execute("DELETE FROM conversation WHERE thread_id=? AND id>?", (thread_id, last))
    return [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]


def _is_clean_user_turn(msg: dict) -> bool:
    if msg["role"] != "user":
        return False
    c = msg["content"]
    return isinstance(c, str) or not any(b.get("type") == "tool_result" for b in c)


def load_history(conn: sqlite3.Connection, thread_id: int, limit: int | None = None) -> list[dict]:
    """The thread's messages.

    The agent loads whole threads and never slides a window: on Opus 5.5, dropping leading messages
    invalidates replayed thinking blocks. Long threads roll over to a new thread instead (worker).
    With `limit`, the window is extended backwards to the nearest clean user turn, so it never starts
    in the middle of a tool exchange.
    """
    rows = conn.execute("SELECT role, content FROM conversation WHERE thread_id=? ORDER BY id",
                        (thread_id,)).fetchall()
    msgs = [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]
    start = 0 if limit is None else max(0, len(msgs) - limit)
    while start > 0 and not _is_clean_user_turn(msgs[start]):
        start -= 1
    msgs = msgs[start:]
    while msgs and not _is_clean_user_turn(msgs[0]):
        msgs.pop(0)
    return msgs
