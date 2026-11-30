"""Timers: one-off and recurring reminders / scheduled agent tasks."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from agent.util import iso, parse_iso, utcnow

UTC = timezone.utc
LATE_AFTER = timedelta(seconds=120)


def parse_when(when: str, tz: str, now: datetime) -> datetime:
    try:
        dt = datetime.fromisoformat(when.strip())
    except ValueError as e:
        raise ValueError(f"could not parse time {when!r}; use ISO format like 2026-12-01T09:00") from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    dt = dt.astimezone(UTC)
    if dt <= now:
        raise ValueError("time is in the past")
    return dt


def _rule(rrule: str, tz: str, dtstart_utc: datetime):
    local_start = dtstart_utc.astimezone(ZoneInfo(tz)).replace(tzinfo=None)
    return rrulestr(rrule, dtstart=local_start)


def next_occurrence(rrule: str, tz: str, after_utc: datetime, dtstart_utc: datetime) -> datetime | None:
    zone = ZoneInfo(tz)
    after_local = after_utc.astimezone(zone).replace(tzinfo=None)
    nxt = _rule(rrule, tz, dtstart_utc).after(after_local, inc=False)
    if nxt is None:
        return None
    return nxt.replace(tzinfo=zone).astimezone(UTC)


def create_timer(conn: sqlite3.Connection, *, when_utc: datetime, text: str, tz: str,
                 rrule: str | None = None, action: str = "reminder") -> int:
    if rrule:
        try:
            _rule(rrule, tz, when_utc)
        except Exception as e:
            raise ValueError(f"invalid recurrence rule {rrule!r}: {e}") from e
    cur = conn.execute(
        "INSERT INTO timers(recurrence, action, fire_at, rrule, timezone, text, dtstart, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        ("recurring" if rrule else "once", action, iso(when_utc), rrule, tz, text, iso(when_utc), iso(utcnow())),
    )
    return cur.lastrowid


def list_active(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM timers WHERE status='active' ORDER BY fire_at").fetchall()


def cancel(conn: sqlite3.Connection, timer_id: int) -> bool:
    return conn.execute(
        "UPDATE timers SET status='cancelled' WHERE id=? AND status='active'", (timer_id,)
    ).rowcount == 1


def due(conn: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    rows = conn.execute("SELECT * FROM timers WHERE status='active' ORDER BY fire_at").fetchall()
    return [r for r in rows if parse_iso(r["fire_at"]) <= now]


def complete_fire(conn: sqlite3.Connection, row: sqlite3.Row, fired_at: datetime) -> None:
    if row["recurrence"] == "recurring":
        nxt = next_occurrence(row["rrule"], row["timezone"], after_utc=fired_at,
                              dtstart_utc=parse_iso(row["dtstart"] or row["fire_at"]))
        if nxt is not None:
            conn.execute("UPDATE timers SET fire_at=?, last_fired_at=? WHERE id=?",
                         (iso(nxt), iso(fired_at), row["id"]))
            return
    conn.execute("UPDATE timers SET status='done', last_fired_at=? WHERE id=?", (iso(fired_at), row["id"]))


def is_late(row: sqlite3.Row, now: datetime) -> bool:
    return now - parse_iso(row["fire_at"]) > LATE_AFTER
