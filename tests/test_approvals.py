import asyncio
from datetime import datetime, timezone

from agent import approvals
from agent.approver import Approver
from agent.tools import Tool, schema

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def _make(conn, thread_id=1):
    return approvals.create_approval(conn, thread_id=thread_id, tool_use_id="tu1", tool_name="gh_create_issue",
                                     tool_input={"repo": "a/b"}, other_results=[], now=NOW)


def test_create_and_get(conn):
    aid = _make(conn)
    row = approvals.get(conn, aid)
    assert row["tool_name"] == "gh_create_issue" and row["status"] == "pending"


def test_resolve_only_once(conn):
    aid = _make(conn)
    assert approvals.resolve(conn, aid, "approved") is True
    assert approvals.resolve(conn, aid, "rejected") is False
    assert approvals.get(conn, aid)["status"] == "approved"


def test_expire_all_pending(conn):
    a, b = _make(conn), _make(conn)
    approvals.resolve(conn, a, "approved")
    assert approvals.expire_all_pending(conn) == 1
    assert approvals.get(conn, b)["status"] == "expired" and approvals.get(conn, a)["status"] == "approved"


def test_set_message_id(conn):
    aid = _make(conn)
    approvals.set_message_id(conn, aid, 555)
    assert approvals.get(conn, aid)["telegram_message_id"] == 555


# ---- Approver: waits for the owner's tap ----

class CardOutbox:
    def __init__(self):
        self.cards, self.edits = [], []

    async def send_approval_card(self, approval_id, text):
        self.cards.append((approval_id, text))
        return 900 + approval_id

    async def edit_card(self, message_id, text):
        self.edits.append((message_id, text))


TOOL = Tool("gh_create_issue", "d", schema(), None, True, lambda i: f"Create issue in {i['repo']}")


async def _request_then(approver, action):
    task = asyncio.create_task(approver.request(1, "tu1", TOOL, {"repo": "a/b"}))
    for _ in range(20):
        await asyncio.sleep(0)
        if approver.pending_ids():
            break
    aid = approver.pending_ids()[0]
    action(aid)
    return aid, await task


async def test_tap_approve(conn):
    out = CardOutbox()
    ap = Approver(conn, out, timeout_s=5)
    aid, status = await _request_then(ap, lambda aid: ap.decide(aid, True))
    assert status == "approved" and approvals.get(conn, aid)["status"] == "approved"
    assert out.cards == [(aid, "Create issue in a/b")]
    assert approvals.get(conn, aid)["telegram_message_id"] == 900 + aid
    assert out.edits and "Approved" in out.edits[-1][1] and ap.pending_ids() == []


async def test_tap_reject(conn):
    ap = Approver(conn, CardOutbox(), timeout_s=5)
    aid, status = await _request_then(ap, lambda aid: ap.decide(aid, False))
    assert status == "rejected" and approvals.get(conn, aid)["status"] == "rejected"


async def test_new_message_skips_pending(conn):
    out = CardOutbox()
    ap = Approver(conn, out, timeout_s=5)
    aid, status = await _request_then(ap, lambda aid: ap.cancel_pending())
    assert status == "auto" and approvals.get(conn, aid)["status"] == "rejected"
    assert "Skipped" in out.edits[-1][1]


async def test_timeout_expires(conn):
    out = CardOutbox()
    ap = Approver(conn, out, timeout_s=0.01)
    status = await ap.request(1, "tu1", TOOL, {"repo": "a/b"})
    assert status == "expired" and "Expired" in out.edits[-1][1]


async def test_stale_decision_returns_false(conn):
    ap = Approver(conn, CardOutbox(), timeout_s=5)
    assert ap.decide(12345, True) is False
