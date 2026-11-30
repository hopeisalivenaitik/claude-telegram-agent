from datetime import datetime, timedelta, timezone

from agent import approvals

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def _make(conn, thread_id=1):
    return approvals.create_approval(conn, thread_id=thread_id, tool_use_id="tu1", tool_name="gh_create_issue",
                                     tool_input={"repo": "a/b"}, other_results=[{"type": "tool_result"}], now=NOW)


def test_create_and_get(conn):
    aid = _make(conn)
    row = approvals.get(conn, aid)
    assert row["tool_name"] == "gh_create_issue" and row["status"] == "pending"
    assert approvals.pending_for_thread(conn, 1)["id"] == aid
    assert approvals.pending_for_thread(conn, 2) is None


def test_resolve_only_once(conn):
    aid = _make(conn)
    assert approvals.resolve(conn, aid, "approved") is True
    assert approvals.resolve(conn, aid, "rejected") is False
    assert approvals.get(conn, aid)["status"] == "approved"
    assert approvals.pending_for_thread(conn, 1) is None


def test_expired_listing(conn):
    aid = _make(conn)
    assert approvals.expired(conn, NOW + timedelta(hours=23)) == []
    assert [r["id"] for r in approvals.expired(conn, NOW + timedelta(hours=24, seconds=1))] == [aid]


def test_set_message_id(conn):
    aid = _make(conn)
    approvals.set_message_id(conn, aid, 555)
    assert approvals.get(conn, aid)["telegram_message_id"] == 555
