from datetime import datetime, timedelta, timezone

import pytest

from agent import inbox, memory, timers
from agent.claude_runner import RunResult
from agent.scheduler import tick
from agent.tools import ToolContext
from agent.worker import process_batch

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


class FakeRunner:
    def __init__(self, results=None, raise_exc=None):
        self.results = list(results or [])
        self.raise_exc = raise_exc
        self.turns = []

    async def run_turn(self, ctx, thread_id, prompt):
        self.turns.append((thread_id, prompt))
        if self.raise_exc:
            raise self.raise_exc
        return self.results.pop(0) if self.results else RunResult("ok", "done")


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW, github=None)


async def test_batch_joins_messages_with_context(ctx):
    inbox.enqueue(ctx.conn, "user_message", {"text": "first"}, "tg:1")
    inbox.enqueue(ctx.conn, "user_message", {"text": "second"}, "tg:2")
    runner, out = FakeRunner(), FakeOutbox()
    await process_batch(ctx.conn, runner, ctx, out)
    assert len(runner.turns) == 1
    prompt = runner.turns[0][1]
    assert prompt.startswith("[Context] Current local time: Monday 2026-11-30 17:30")
    assert prompt.endswith("first\n\nsecond")
    assert out.sent == ["ok"] and out.typed >= 1
    assert {r["status"] for r in ctx.conn.execute("SELECT status FROM inbox")} == {"done"}


async def test_context_includes_memory(ctx):
    memory.append_note(ctx.conn, "lives in Pune")
    memory.append_note(ctx.conn, "answer briefly", key="instructions")
    inbox.enqueue(ctx.conn, "user_message", {"text": "x"}, "tg:1")
    runner = FakeRunner()
    await process_batch(ctx.conn, runner, ctx, FakeOutbox())
    assert "lives in Pune" in runner.turns[0][1] and "answer briefly" in runner.turns[0][1]


async def test_empty_reply_sends_nothing(ctx):
    inbox.enqueue(ctx.conn, "user_message", {"text": "x"}, "tg:1")
    out = FakeOutbox()
    await process_batch(ctx.conn, FakeRunner([RunResult("", "done")]), ctx, out)
    assert out.sent == []


async def test_failure_retries_then_notifies_owner(ctx):
    eid = inbox.enqueue(ctx.conn, "user_message", {"text": "x"}, "tg:1")
    out = FakeOutbox()
    runner = FakeRunner(raise_exc=RuntimeError("api down"))
    for _ in range(3):
        await process_batch(ctx.conn, runner, ctx, out)
    assert out.sent == ["⚠️ That failed: api down"] and len(runner.turns) == 3
    assert ctx.conn.execute("SELECT status FROM inbox WHERE id=?", (eid,)).fetchone()["status"] == "failed"


async def test_agent_task_runs_as_scheduled_turn(ctx):
    inbox.enqueue(ctx.conn, "agent_task", {"text": "send news brief"}, "timer:1:x")
    runner = FakeRunner()
    await process_batch(ctx.conn, runner, ctx, FakeOutbox())
    assert runner.turns[0][1].endswith("[Scheduled task] send news brief")


async def test_turns_use_current_thread(ctx):
    t1 = memory.current_thread(ctx.conn)
    inbox.enqueue(ctx.conn, "user_message", {"text": "a"}, "tg:1")
    runner = FakeRunner()
    await process_batch(ctx.conn, runner, ctx, FakeOutbox())
    t2 = memory.new_thread(ctx.conn)
    inbox.enqueue(ctx.conn, "user_message", {"text": "b"}, "tg:2")
    await process_batch(ctx.conn, runner, ctx, FakeOutbox())
    assert [t for t, _ in runner.turns] == [t1, t2]


async def test_legacy_approval_event_is_dropped(ctx):
    inbox.enqueue(ctx.conn, "approval_decision", {"approval_id": 1, "approved": True}, "ap:1")
    runner, out = FakeRunner(), FakeOutbox()
    await process_batch(ctx.conn, runner, ctx, out)
    assert runner.turns == [] and out.sent == []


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
