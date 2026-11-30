"""Token usage -> USD cost, and daily spend tracking."""
from __future__ import annotations

import sqlite3

from agent.util import iso, utcnow

# USD per million tokens for claude-opus-5-5
PRICE_IN, PRICE_OUT, PRICE_CACHE_WRITE, PRICE_CACHE_READ = 4.00, 20.00, 5.00, 0.20
PRICE_WEB_SEARCH = 0.01  # per request


def cost_of(usage: dict) -> float:
    g = lambda k: usage.get(k) or 0  # noqa: E731
    searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
    return (g("input_tokens") * PRICE_IN + g("output_tokens") * PRICE_OUT
            + g("cache_creation_input_tokens") * PRICE_CACHE_WRITE
            + g("cache_read_input_tokens") * PRICE_CACHE_READ) / 1_000_000 + searches * PRICE_WEB_SEARCH


def record(conn: sqlite3.Connection, cost: float, detail: str, day: str) -> None:
    conn.execute("INSERT INTO usage(day, cost_usd, detail, created_at) VALUES (?,?,?,?)",
                 (day, cost, detail, iso(utcnow())))


def spent_today(conn: sqlite3.Connection, day: str) -> float:
    return conn.execute("SELECT COALESCE(SUM(cost_usd),0) s FROM usage WHERE day=?", (day,)).fetchone()["s"]
