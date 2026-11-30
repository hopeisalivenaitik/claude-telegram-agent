from datetime import datetime, timedelta, timezone

import pytest

from agent import approvals, inbox, memory, timers
from agent.llm import RunResult
from agent.scheduler import tick
from agent.tools import Registry, Tool, ToolContext, schema
from agent.worker import AUTO_REJECT, process_batch

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


class FakeOutbox:
    def __init__(self):
        self.sent, self.cards, self.typed = [], [], 0

    async def typing(self):
        self.typed += 1

    async def send(self, text):
        self.sent.append(text)
        return 100 + len(self.sent)

    async def send_approval_card(self, approval_id, text):
        self.cards.append((approval_id, text))
        return 900

    async def edit_card(self, message_id, text):
        pass


def last_user(history):
    return next(m for m in reversed(history) if m["role"] == "user")


class FakeLoop:
    def __init__(self, results=None, raise_exc=None):
        self.results = list(results or [])
        self.raise_exc = raise_exc
        self.runs, self.resumes = [], []
        self.registry = Registry([Tool("write", "w", schema(), None, True, lambda i: f"WRITE {i}")])

    async def run(self, ctx, thread_id):
        if self.raise_exc:
            raise self.raise_exc
        self.runs.append(memory.load_history(ctx.conn, thread_id, 100))
        return self.results.pop(0) if self.results else RunResult("ok", "done")

    async def resume_after_approval(self, ctx, row, approved):
        self.resumes.append((row["id"], approved))
        return self.results.pop(0) if self.results else RunResult("resumed", "done")


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW, github=None)


async def test_batch_joins_messages(ctx):
    inbox.enqueue(ctx.conn, "user_message", {"text": "first"}, "tg:1")
    inbox.enqueue(ctx.conn, "user_message", {"text": "second"}, "tg:2")
    loop, out = FakeLoop(), FakeOutbox()
    await process_batch(ctx.conn, loop, ctx, out)
    assert len(loop.runs) == 1 and last_user(loop.runs[0]) == {"role": "user", "content": "first\n\nsecond"}
    assert out.sent == ["ok"] and out.typed >= 1
    assert {r["status"] for r in ctx.conn.execute("SELECT status FROM inbox")} == {"done"}


async def test_empty_reply_sends_nothing(ctx):
    inbox.enqueue(ctx.conn, "user_message", {"text": "x"}, "tg:1")
    out = FakeOutbox()
    await process_batch(ctx.conn, FakeLoop([RunResult("", "done")]), ctx, out)
    assert out.sent == []


async def _pending(ctx):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "do it")
    memory.append_message(ctx.conn, t, "assistant", [{"type": "tool_use", "id": "w", "name": "write", "input": {}}])
    return approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write", tool_input={},
                                     other_results=[], now=NOW)


async def test_new_message_auto_rejects_pending_approval(ctx):
    aid = await _pending(ctx)
    inbox.enqueue(ctx.conn, "user_message", {"text": "never mind, something else"}, "tg:5")
    loop, out = FakeLoop(), FakeOutbox()
    await process_batch(ctx.conn, loop, ctx, out)
    assert approvals.get(ctx.conn, aid)["status"] == "rejected"
    assert loop.resumes == []  # no extra model call
    last = last_user(loop.runs[0])
    assert last["role"] == "user"
    assert last["content"][0] == {"type": "tool_result", "tool_use_id": "w", "content": AUTO_REJECT}
    assert last["content"][-1] == {"type": "text", "text": "never mind, something else"}
    assert out.sent == ["ok"]


async def test_approval_decision_resumes(ctx):
    aid = await _pending(ctx)
    inbox.enqueue(ctx.conn, "approval_decision", {"approval_id": aid, "approved": True}, f"ap:{aid}")
    loop, out = FakeLoop(), FakeOutbox()
    await process_batch(ctx.conn, loop, ctx, out)
    assert approvals.get(ctx.conn, aid)["status"] == "approved"
    assert loop.resumes == [(aid, True)] and out.sent == ["resumed"]


async def test_stale_approval_decision_ignored(ctx):
    aid = await _pending(ctx)
    approvals.resolve(ctx.conn, aid, "rejected")
    inbox.enqueue(ctx.conn, "approval_decision", {"approval_id": aid, "approved": True}, f"ap:{aid}")
    loop, out = FakeLoop(), FakeOutbox()
    await process_batch(ctx.conn, loop, ctx, out)
    assert loop.resumes == [] and out.sent == ["That approval is no longer pending (it was rejected)."]


async def test_awaiting_approval_sends_card_and_stores_message_id(ctx):
    t = memory.current_thread(ctx.conn)
    aid = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write",
                                    tool_input={"a": 1}, other_results=[], now=NOW)
    inbox.enqueue(ctx.conn, "user_message", {"text": "go"}, "tg:1")
    approvals.resolve(ctx.conn, aid, "rejected")  # not pending during the message
    aid2 = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w2", tool_name="write",
                                     tool_input={"a": 2}, other_results=[], now=NOW)
    approvals.resolve(ctx.conn, aid2, "rejected")
    aid3 = None

    class Loop(FakeLoop):
        async def run(self, ctx, thread_id):
            nonlocal aid3
            aid3 = approvals.create_approval(ctx.conn, thread_id=thread_id, tool_use_id="w3", tool_name="write",
                                             tool_input={"a": 3}, other_results=[], now=NOW)
            return RunResult("I'll open a PR", "awaiting_approval", aid3)

    out = FakeOutbox()
    await process_batch(ctx.conn, Loop(), ctx, out)
    assert out.sent == ["I'll open a PR"]
    assert out.cards == [(aid3, "WRITE {'a': 3}")]
    assert approvals.get(ctx.conn, aid3)["telegram_message_id"] == 900


async def test_failure_retries_then_notifies_owner(ctx):
    eid = inbox.enqueue(ctx.conn, "user_message", {"text": "x"}, "tg:1")
    out = FakeOutbox()
    loop = FakeLoop(raise_exc=RuntimeError("api down"))
    for _ in range(3):
        await process_batch(ctx.conn, loop, ctx, out)
    assert out.sent == ["⚠️ That failed: api down"]
    assert ctx.conn.execute("SELECT status FROM inbox WHERE id=?", (eid,)).fetchone()["status"] == "failed"
    t = memory.current_thread(ctx.conn)
    user_msgs = [m for m in memory.load_history(ctx.conn, t, 100) if m["role"] == "user"]
    assert len(user_msgs) == 1  # not re-appended on retry


async def test_agent_task_runs_as_scheduled_turn(ctx):
    inbox.enqueue(ctx.conn, "agent_task", {"text": "send news brief"}, "timer:1:x")
    loop, out = FakeLoop(), FakeOutbox()
    await process_batch(ctx.conn, loop, ctx, out)
    assert last_user(loop.runs[0])["content"] == "[Scheduled task] send news brief"


# ---- scheduler ----

class Wake:
    def __init__(self):
        self.n = 0

    def set(self):
        self.n += 1


async def test_scheduler_sends_reminder_then_completes(conn):
    timers.create_timer(conn, when_utc=NOW, text="stretch", tz="UTC")
    out, wake = FakeOutbox(), Wake()
    await tick(conn, out, wake, NOW + timedelta(seconds=10))
    await tick(conn, out, wake, NOW + timedelta(seconds=30))
    assert out.sent == ["⏰ stretch"]


async def test_scheduler_late_prefix(conn):
    timers.create_timer(conn, when_utc=NOW, text="stretch", tz="UTC")
    out = FakeOutbox()
    await tick(conn, out, Wake(), NOW + timedelta(minutes=10))
    assert out.sent == ["⏰ (late) stretch"]


async def test_scheduler_send_failure_keeps_timer(conn):
    timers.create_timer(conn, when_utc=NOW, text="stretch", tz="UTC")

    class Broken(FakeOutbox):
        async def send(self, text):
            raise RuntimeError("telegram down")

    await tick(conn, Broken(), Wake(), NOW + timedelta(seconds=5))
    assert len(timers.due(conn, NOW + timedelta(seconds=5))) == 1


async def test_agent_task_enqueued_once_per_occurrence(conn):
    timers.create_timer(conn, when_utc=NOW, text="brief", tz="UTC", rrule="FREQ=DAILY", action="agent_task")
    wake = Wake()
    await tick(conn, FakeOutbox(), wake, NOW + timedelta(seconds=5))
    await tick(conn, FakeOutbox(), wake, NOW + timedelta(seconds=20))
    rows = conn.execute("SELECT kind, payload FROM inbox").fetchall()
    assert len(rows) == 1 and rows[0]["kind"] == "agent_task" and wake.n == 1


async def test_expired_approval_enqueued(conn):
    aid = approvals.create_approval(conn, thread_id=1, tool_use_id="w", tool_name="write", tool_input={},
                                    other_results=[], now=NOW)
    wake = Wake()
    await tick(conn, FakeOutbox(), wake, NOW + timedelta(hours=25))
    row = conn.execute("SELECT kind, payload FROM inbox").fetchone()
    assert row["kind"] == "approval_decision" and '"approved": null' in row["payload"]
    assert str(aid) in row["payload"]
