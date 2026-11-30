"""Regression tests for the final-review findings (C1, I1–I6, M1)."""
import json
from datetime import datetime, timezone

import pytest

from agent import approvals, inbox, memory
from agent.llm import AgentLoop
from agent.tools import Registry, ToolContext
from agent.worker import process_batch
from tests.test_llm import TOOLS, FakeClient, msg, text, tool_use
from tests.test_worker import FakeOutbox

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW)


def unanswered(ms):
    bad = []
    for i, m in enumerate(ms):
        if m["role"] == "assistant" and isinstance(m["content"], list):
            ids = [b["id"] for b in m["content"] if b.get("type") == "tool_use"]
            nxt = ms[i + 1]["content"] if i + 1 < len(ms) else []
            got = [b.get("tool_use_id") for b in nxt if isinstance(b, dict) and b.get("type") == "tool_result"] \
                if isinstance(nxt, list) else []
            if set(ids) - set(got):
                bad.append(i)
    return bad


def result_ids(ms):
    return [b["tool_use_id"] for m in ms if isinstance(m["content"], list)
            for b in m["content"] if b.get("type") == "tool_result"]


# ---- C1: frozen system, context via mid-conversation system message ----

async def test_system_identical_across_turns_and_time(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "a")
    client = FakeClient([msg([{"type": "thinking", "thinking": "", "signature": "s"}, text("x")]), msg([text("y")])])
    loop = AgentLoop(client, Registry(TOOLS), settings)
    await loop.run(ctx, t)
    ctx.now = lambda: datetime(2026, 11, 30, 12, 5, tzinfo=timezone.utc)
    memory.append_note(ctx.conn, "likes tea")
    memory.append_message(ctx.conn, t, "user", "b")
    await loop.run(ctx, t)
    c = client.beta.messages.calls
    assert c[0]["system"] == c[1]["system"]
    assert c[0]["tools"] == c[1]["tools"]


async def test_params_have_top_level_cache_and_drop_block(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "a")
    client = FakeClient([msg([text("x")])])
    await AgentLoop(client, Registry(TOOLS), settings).run(ctx, t)
    p = client.beta.messages.calls[0]
    assert p["cache_control"] == {"type": "ephemeral"}
    assert p["thinking"] == {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
    assert "thinking-binding-controls-2026-08-01" in p["betas"]
    assert "server-side-fallback-2026-07-01" in p["betas"]


async def test_worker_appends_context_system_message_after_user_turn(ctx, settings):
    memory.append_note(ctx.conn, "likes tea")
    inbox.enqueue(ctx.conn, "user_message", {"text": "hi"}, "tg:1")
    client = FakeClient([msg([text("hello")])])
    await process_batch(ctx.conn, AgentLoop(client, Registry(TOOLS), settings), ctx, FakeOutbox())
    sent = client.beta.messages.calls[0]["messages"]
    assert sent[0] == {"role": "user", "content": "hi"}
    assert sent[1]["role"] == "system" and "17:30" in sent[1]["content"] and "likes tea" in sent[1]["content"]
    assert len(sent) == 2


async def test_history_is_never_slid(ctx, settings):
    t = memory.current_thread(ctx.conn)
    for i in range(30):
        memory.append_message(ctx.conn, t, "user", f"q{i}")
        memory.append_message(ctx.conn, t, "assistant", [text(f"a{i}")])
    memory.append_message(ctx.conn, t, "user", "last")
    client = FakeClient([msg([text("x")])])
    await AgentLoop(client, Registry(TOOLS), settings).run(ctx, t)
    assert client.beta.messages.calls[0]["messages"][0] == {"role": "user", "content": "q0"}


async def test_long_thread_rolls_over_at_user_turn(ctx, settings, monkeypatch):
    import agent.worker as w
    monkeypatch.setattr(w, "ROLLOVER_MESSAGES", 10)
    t = memory.current_thread(ctx.conn)
    for i in range(6):
        memory.append_message(ctx.conn, t, "user", f"q{i}")
        memory.append_message(ctx.conn, t, "assistant", [text(f"a{i}")])
    inbox.enqueue(ctx.conn, "user_message", {"text": "new q"}, "tg:9")
    client = FakeClient([msg([text("x")])])
    await process_batch(ctx.conn, AgentLoop(client, Registry(TOOLS), settings), ctx, FakeOutbox())
    assert memory.current_thread(ctx.conn) != t
    assert client.beta.messages.calls[0]["messages"][0] == {"role": "user", "content": "new q"}


# ---- I1: crash mid-tool must not brick the thread ----

async def test_requeued_message_after_crash_mid_tool(ctx, settings):
    t = memory.current_thread(ctx.conn)
    eid = inbox.enqueue(ctx.conn, "user_message", {"text": "hi"}, "tg:1")
    inbox.claim_batch(ctx.conn)
    inbox.mark_appended(ctx.conn, [eid])
    memory.append_message(ctx.conn, t, "user", "hi")
    memory.append_message(ctx.conn, t, "assistant", [tool_use("a", "echo", {"x": "1"})])
    inbox.requeue_stale(ctx.conn)
    client = FakeClient([msg([text("done")])])
    await process_batch(ctx.conn, AgentLoop(client, Registry(TOOLS), settings), ctx, FakeOutbox())
    sent = client.beta.messages.calls[0]["messages"]
    assert unanswered(sent) == []
    assert [m["content"] for m in sent if m["role"] == "user" and isinstance(m["content"], str)] == ["hi"]


async def test_new_message_after_dangling_tool_use_is_repaired(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "hi")
    memory.append_message(ctx.conn, t, "assistant", [tool_use("a", "echo", {"x": "1"})])
    inbox.enqueue(ctx.conn, "user_message", {"text": "hello?"}, "tg:2")
    client = FakeClient([msg([text("done")])])
    await process_batch(ctx.conn, AgentLoop(client, Registry(TOOLS), settings), ctx, FakeOutbox())
    assert unanswered(client.beta.messages.calls[0]["messages"]) == []


async def test_max_tokens_with_trailing_tool_use_is_answered(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "hi")
    client = FakeClient([msg([tool_use("a", "echo", {"x": "1"})], "max_tokens"), msg([text("ok")])])
    r = await AgentLoop(client, Registry(TOOLS), settings).run(ctx, t)
    assert r.text == "ok"
    assert unanswered(client.beta.messages.calls[1]["messages"]) == []


# ---- I2: failed card send must not orphan the approval ----

async def test_card_send_failure_then_retry(ctx, settings):
    inbox.enqueue(ctx.conn, "user_message", {"text": "write it"}, "tg:1")
    client = FakeClient([msg([tool_use("w", "write", {"x": "1"})], stop="tool_use"), msg([text("sure")])])
    loop = AgentLoop(client, Registry(TOOLS), settings)

    class Flaky(FakeOutbox):
        n = 0

        async def send_approval_card(self, aid, text):
            Flaky.n += 1
            if Flaky.n == 1:
                raise RuntimeError("telegram down")
            return await super().send_approval_card(aid, text)

    out = Flaky()
    await process_batch(ctx.conn, loop, ctx, out)   # fails at card
    await process_batch(ctx.conn, loop, ctx, out)   # retry re-sends the card
    assert len(out.cards) == 1
    inbox.enqueue(ctx.conn, "user_message", {"text": "next"}, "tg:2")
    await process_batch(ctx.conn, loop, ctx, out)
    ids = result_ids(client.beta.messages.calls[-1]["messages"])
    assert ids.count("w") == 1


# ---- I3: resume after a long loop still has history ----

async def test_long_run_then_approval_resume(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "big job")
    for i in range(21):
        memory.append_message(ctx.conn, t, "assistant", [tool_use(f"e{i}", "echo", {"x": "1"})])
        memory.append_message(ctx.conn, t, "user", [{"type": "tool_result", "tool_use_id": f"e{i}", "content": "x"}])
    memory.append_message(ctx.conn, t, "assistant", [tool_use("w", "write", {"x": "1"})])
    aid = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write",
                                    tool_input={"x": "1"}, other_results=[], now=NOW)
    client = FakeClient([msg([text("PR opened")])])
    loop = AgentLoop(client, Registry(TOOLS), settings)
    approvals.resolve(ctx.conn, aid, "approved")
    r = await loop.resume_after_approval(ctx, approvals.get(ctx.conn, aid), True)
    assert r.text == "PR opened"


# ---- I4: approval decision retried after API failure still replies ----

async def test_approval_decision_retry_after_failure_replies(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "do it")
    memory.append_message(ctx.conn, t, "assistant", [tool_use("w", "write", {"x": "1"})])
    aid = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write",
                                    tool_input={"x": "1"}, other_results=[], now=NOW)
    inbox.enqueue(ctx.conn, "approval_decision", {"approval_id": aid, "approved": True}, f"ap:{aid}")

    class Failing(FakeClient):
        pass
    client = FakeClient([msg([text("PR opened")])])
    calls = {"n": 0}
    orig = client.beta.messages.create

    async def flaky(**p):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("529 overloaded")
        return await orig(**p)
    client.beta.messages.create = flaky
    out = FakeOutbox()
    loop = AgentLoop(client, Registry(TOOLS), settings)
    await process_batch(ctx.conn, loop, ctx, out)  # write runs, API fails
    await process_batch(ctx.conn, loop, ctx, out)  # retry
    assert out.sent == ["PR opened"]


async def test_stale_tap_tells_owner(ctx, settings):
    t = memory.current_thread(ctx.conn)
    aid = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write",
                                    tool_input={}, other_results=[], now=NOW)
    approvals.resolve(ctx.conn, aid, "rejected")
    inbox.enqueue(ctx.conn, "approval_decision", {"approval_id": aid, "approved": True}, f"ap:{aid}")
    out = FakeOutbox()
    await process_batch(ctx.conn, AgentLoop(FakeClient([]), Registry(TOOLS), settings), ctx, out)
    assert out.sent == ["That approval is no longer pending (it was rejected)."]


# ---- I5: truthful, complete cards ----

class EditingOutbox(FakeOutbox):
    def __init__(self):
        super().__init__()
        self.edits = []

    async def edit_card(self, message_id, text):
        self.edits.append((message_id, text))


async def test_card_edited_with_real_outcome(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "do it")
    memory.append_message(ctx.conn, t, "assistant", [tool_use("w", "write", {"x": "1"})])
    aid = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write",
                                    tool_input={"x": "1"}, other_results=[], now=NOW)
    approvals.set_message_id(ctx.conn, aid, 900)
    inbox.enqueue(ctx.conn, "approval_decision", {"approval_id": aid, "approved": None}, f"ap-exp:{aid}")
    out = EditingOutbox()
    await process_batch(ctx.conn, AgentLoop(FakeClient([msg([text("ok")])]), Registry(TOOLS), settings), ctx, out)
    assert out.edits and out.edits[0][0] == 900 and "Expired" in out.edits[0][1]


async def test_auto_reject_edits_card(ctx, settings):
    t = memory.current_thread(ctx.conn)
    memory.append_message(ctx.conn, t, "user", "do it")
    memory.append_message(ctx.conn, t, "assistant", [tool_use("w", "write", {"x": "1"})])
    aid = approvals.create_approval(ctx.conn, thread_id=t, tool_use_id="w", tool_name="write",
                                    tool_input={"x": "1"}, other_results=[], now=NOW)
    approvals.set_message_id(ctx.conn, aid, 901)
    inbox.enqueue(ctx.conn, "user_message", {"text": "other"}, "tg:3")
    out = EditingOutbox()
    await process_batch(ctx.conn, AgentLoop(FakeClient([msg([text("ok")])]), Registry(TOOLS), settings), ctx, out)
    assert out.edits and out.edits[0][0] == 901 and "Skipped" in out.edits[0][1]


def test_code_change_card_previews_content_and_flags_workflows():
    from agent.tools.github_tools import github_tools
    tool = next(t for t in github_tools() if t.name == "gh_propose_code_change")
    body = "\n".join(f"line {i}" for i in range(100))
    card = tool.describe({"repo": "me/app", "branch_slug": "x", "title": "T", "body": "", "base": None,
                          "files": [{"path": ".github/workflows/ci.yml", "content": "on: push\n"},
                                    {"path": "a.py", "content": body}]})
    assert "on: push" in card and "line 0" in card
    assert "more lines" in card
    assert "⚠️" in card and "workflow" in card.lower()


def test_long_issue_body_marked_truncated():
    from agent.tools.github_tools import github_tools
    tool = next(t for t in github_tools() if t.name == "gh_create_issue")
    card = tool.describe({"repo": "me/app", "title": "T", "body": "x" * 3000})
    assert "(truncated)" in card


# ---- I6: standing instructions can be set ----

async def test_instruction_tools(ctx):
    from agent.tools.memory_tools import memory_tools
    reg = Registry(memory_tools())
    await reg.get("add_instruction").handler(ctx, {"instruction": "Always answer in English"})
    assert "Always answer in English" in memory.get_memory(ctx.conn, "instructions")
    await reg.get("remove_instruction").handler(ctx, {"fragment": "English"})
    assert memory.get_memory(ctx.conn, "instructions") == ""


# ---- M1 (regraded Important): edited messages don't re-run ----

def test_edited_message_ignored(conn, settings):
    import asyncio
    from telegram import Chat, Message, Update, User
    from telegram.ext import MessageHandler

    from agent.telegram_io import build_application
    app = build_application(settings, conn, asyncio.Event())
    h = next(h for h in app.handlers[0] if isinstance(h, MessageHandler))
    m = Message(1, datetime.now(), Chat(42, "private"), from_user=User(42, "x", False), text="fixed typo")
    assert not h.check_update(Update(2, edited_message=m))
    assert h.check_update(Update(3, message=m))
