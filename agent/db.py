"""SQLite connection and schema."""
from __future__ import annotations

import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, source_id TEXT UNIQUE, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, appended INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS timers(
  id INTEGER PRIMARY KEY, recurrence TEXT NOT NULL, action TEXT NOT NULL, fire_at TEXT NOT NULL,
  rrule TEXT, timezone TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
  dtstart TEXT, last_fired_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memory(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS threads(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, session_id TEXT);
CREATE TABLE IF NOT EXISTS conversation(
  id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL REFERENCES threads(id), role TEXT NOT NULL,
  content TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL, tool_use_id TEXT NOT NULL, tool_name TEXT NOT NULL,
  tool_input TEXT NOT NULL, other_results TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  telegram_message_id INTEGER, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage(
  id INTEGER PRIMARY KEY, day TEXT NOT NULL, cost_usd REAL NOT NULL, detail TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_inbox_status ON inbox(status);
CREATE INDEX IF NOT EXISTS idx_timers_due ON timers(status, fire_at);
CREATE INDEX IF NOT EXISTS idx_conv_thread ON conversation(thread_id, id);
"""


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    if "session_id" not in {r[1] for r in conn.execute("PRAGMA table_info(threads)")}:
        conn.execute("ALTER TABLE threads ADD COLUMN session_id TEXT")  # DBs from before the CLI switch
    conn.commit()


def connect(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn
