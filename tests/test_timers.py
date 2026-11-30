from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from agent import timers

UTC = timezone.utc


def test_parse_naive_uses_owner_tz():
    now = datetime(2026, 11, 30, tzinfo=UTC)
    dt = timers.parse_when("2026-12-01T09:00", "Asia/Kolkata", now)
    assert dt == datetime(2026, 12, 1, 3, 30, tzinfo=UTC)


def test_parse_with_offset_kept():
    now = datetime(2026, 11, 30, tzinfo=UTC)
    dt = timers.parse_when("2026-12-01T09:00+00:00", "Asia/Kolkata", now)
    assert dt == datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def test_parse_past_rejected():
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    with pytest.raises(ValueError, match="time is in the past"):
        timers.parse_when("2026-11-30T10:00", "UTC", now)


def test_parse_garbage_rejected():
    with pytest.raises(ValueError):
        timers.parse_when("next friday", "UTC", datetime(2026, 11, 30, tzinfo=UTC))


def test_due_and_complete_once(conn):
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    tid = timers.create_timer(conn, when_utc=now + timedelta(minutes=1), text="stretch", tz="UTC")
    assert timers.due(conn, now) == []
    rows = timers.due(conn, now + timedelta(minutes=1))
    assert [r["id"] for r in rows] == [tid]
    timers.complete_fire(conn, rows[0], now + timedelta(minutes=1))
    assert timers.due(conn, now + timedelta(hours=1)) == []
    assert timers.list_active(conn) == []


def test_recurring_advances_to_future_after_downtime(conn):
    tz = "Asia/Kolkata"
    local = ZoneInfo(tz)
    first = datetime(2026, 11, 27, 8, 0, tzinfo=local).astimezone(UTC)
    tid = timers.create_timer(conn, when_utc=first, text="standup", tz=tz, rrule="FREQ=DAILY")
    now = datetime(2026, 11, 30, 10, 0, tzinfo=local).astimezone(UTC)
    rows = timers.due(conn, now)
    assert len(rows) == 1
    timers.complete_fire(conn, rows[0], now)
    row = conn.execute("SELECT fire_at FROM timers WHERE id=?", (tid,)).fetchone()
    assert datetime.fromisoformat(row["fire_at"]) == datetime(2026, 12, 1, 8, 0, tzinfo=local)
    assert timers.due(conn, now) == []


def test_recurring_dst():
    tz = "America/New_York"
    start = datetime(2026, 10, 26, 9, 0, tzinfo=ZoneInfo(tz)).astimezone(UTC)
    assert start.hour == 13
    nxt = timers.next_occurrence("FREQ=WEEKLY", tz, after_utc=start, dtstart_utc=start)
    assert nxt == datetime(2026, 11, 2, 14, 0, tzinfo=UTC)


def test_cancel(conn):
    now = datetime(2026, 11, 30, tzinfo=UTC)
    tid = timers.create_timer(conn, when_utc=now + timedelta(days=1), text="x", tz="UTC")
    assert timers.cancel(conn, tid) is True
    assert timers.cancel(conn, tid) is False
    assert timers.list_active(conn) == []


def test_is_late(conn):
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    timers.create_timer(conn, when_utc=now, text="x", tz="UTC")
    row = timers.due(conn, now)[0]
    assert timers.is_late(row, now + timedelta(seconds=120)) is False
    assert timers.is_late(row, now + timedelta(seconds=121)) is True


def test_invalid_rrule_rejected(conn):
    with pytest.raises(ValueError):
        timers.create_timer(conn, when_utc=datetime(2026, 12, 1, tzinfo=UTC), text="x", tz="UTC", rrule="FREQ=BOGUS")
