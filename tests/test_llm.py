from datetime import datetime, timezone

import pytest
from anthropic.types.beta import BetaMessage

from agent import approvals, budget, memory
from agent.llm import AgentLoop
from agent.tools import Registry, Tool, ToolContext, schema

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def msg(content, stop="end_turn", usage=None):
    return BetaMessage.model_validate({
        "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
        "stop_reason": stop, "stop_sequence": None,
        "usage": usage or {"input_tokens": 10, "output_tokens": 5}})


def text(t):
    return {"type": "text", "text": t}


def tool_use(id, name, inp=None):
    return {"type": "tool_use", "id": id, "name": name, "input": inp or {}}


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **params):
        import copy
        self.calls.append(copy.deepcopy(params))
        return self.responses.pop(0)


class FakeClient:
    def __init__(self, responses):
        self.beta = type("B", (), {})()
        self.beta.messages = FakeMessages(responses)


executed = []


async def _echo(ctx, inp):
    executed.append(("echo", inp))
    return f"echo:{inp.get('x')}"


async def _write(ctx, inp):
    executed.append(("write", inp))
    return "written!"


async def _boom(ctx, inp):
    raise RuntimeError("kaboom")


TOOLS = [
    Tool("echo", "e", schema(x={"type": "string"}), _echo),
    Tool("write", "w", schema(x={"type": "string"}), _write, requires_approval=True, describe=lambda i: "do write"),
    Tool("boom", "b", schema(), _boom),
]


@pytest.fixture(autouse=True)
def _reset():
    executed.clear()


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW, github=None)


def start(conn, text_="hello"):
    t = memory.current_thread(conn)
    memory.append_message(conn, t, "user", text_)
    return t


def make(responses, settings):
    client = FakeClient(responses)
    return AgentLoop(client, Registry(TOOLS), settings), client.beta.messages


async def test_simple_reply(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([text("hi there")])], settings)
    r = await loop.run(ctx, t)
    assert r.status == "done" and r.text == "hi there"
    hist = memory.load_history(ctx.conn, t, 100)
    assert hist[-1] == {"role": "assistant", "content": [{"type": "text", "text": "hi there"}]}
    assert budget.spent_today(ctx.conn, "2026-11-30") > 0


async def test_params_include_fallbacks_thinking_effort_cache(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([text("ok")])], settings)
    await loop.run(ctx, t)
    p = m.calls[0]
    assert p["model"] == "claude-opus-5-5" and p["max_tokens"] == 16000
    assert p["thinking"]["type"] == "adaptive"
    assert p["output_config"] == {"effort": "medium"}
    assert "server-side-fallback-2026-07-01" in p["betas"] and p["fallbacks"] == "default"
    assert p["system"][0]["cache_control"] == {"type": "ephemeral"} and len(p["system"]) == 1
    assert any(d.get("type") == "web_search_20260209" for d in p["tools"])
    assert p["messages"] == [{"role": "user", "content": "hello"}]


async def test_tool_roundtrip_appends_results_in_one_message(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("a", "echo", {"x": "1"}), tool_use("b", "echo", {"x": "2"})], "tool_use"),
                    msg([text("done")])], settings)
    r = await loop.run(ctx, t)
    assert r.text == "done"
    second = m.calls[1]["messages"]
    results = second[-1]["content"]
    assert second[-1]["role"] == "user" and [b["tool_use_id"] for b in results] == ["a", "b"]
    assert results[0]["content"] == "echo:1"


async def test_tool_exception_is_error_result(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("a", "boom"), tool_use("b", "nope")], "tool_use"), msg([text("ok")])], settings)
    await loop.run(ctx, t)
    results = m.calls[1]["messages"][-1]["content"]
    assert all(r["is_error"] for r in results)
    assert "kaboom" in results[0]["content"] and "Unknown tool" in results[1]["content"]


async def test_pause_turn_continues(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([text("searching")], "pause_turn"), msg([text("final")])], settings)
    r = await loop.run(ctx, t)
    assert r.text == "final" and len(m.calls) == 2
    assert m.calls[1]["messages"][-1]["role"] == "assistant"


async def test_approval_pause_runs_other_tools_first(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("a", "echo", {"x": "1"}), tool_use("w", "write", {"x": "y"})], "tool_use")],
                   settings)
    r = await loop.run(ctx, t)
    assert r.status == "awaiting_approval" and r.approval_id
    assert executed == [("echo", {"x": "1"})]
    row = approvals.get(ctx.conn, r.approval_id)
    assert row["tool_use_id"] == "w" and row["tool_name"] == "write"
    assert '"tool_use_id": "a"' in row["other_results"]


async def test_second_gated_tool_in_same_turn_is_refused(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("w1", "write", {"x": "1"}), tool_use("w2", "write", {"x": "2"})], "tool_use")],
                   settings)
    r = await loop.run(ctx, t)
    row = approvals.get(ctx.conn, r.approval_id)
    assert row["tool_use_id"] == "w1" and "Only one approval-gated action" in row["other_results"]


async def test_resume_approved_executes_tool(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("a", "echo", {"x": "1"}), tool_use("w", "write", {"x": "y"})], "tool_use"),
                    msg([text("PR opened")])], settings)
    r = await loop.run(ctx, t)
    row = approvals.get(ctx.conn, r.approval_id)
    r2 = await loop.resume_after_approval(ctx, row, True)
    assert r2.text == "PR opened" and ("write", {"x": "y"}) in executed
    results = m.calls[1]["messages"][-1]["content"]
    assert [b["tool_use_id"] for b in results] == ["a", "w"] and results[1]["content"] == "written!"


async def test_resume_rejected_sends_rejection_result(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("w", "write", {"x": "y"})], "tool_use"), msg([text("ok, not doing it")])], settings)
    r = await loop.run(ctx, t)
    await loop.resume_after_approval(ctx, approvals.get(ctx.conn, r.approval_id), False)
    res = m.calls[1]["messages"][-1]["content"][0]
    assert res["content"] == "User rejected this action; not performed."
    assert ("write", {"x": "y"}) not in executed


async def test_resume_expired(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use("w", "write", {"x": "y"})], "tool_use"), msg([text("ok")])], settings)
    r = await loop.run(ctx, t)
    await loop.resume_after_approval(ctx, approvals.get(ctx.conn, r.approval_id), None)
    assert m.calls[1]["messages"][-1]["content"][0]["content"] == "Approval expired after 24h; not performed."


async def test_budget_exceeded_short_circuits(ctx, settings):
    t = start(ctx.conn)
    budget.record(ctx.conn, 3.0, "x", "2026-11-30")
    loop, m = make([], settings)
    r = await loop.run(ctx, t)
    assert r.status == "budget" and m.calls == []
    assert r.text == "Daily budget reached — I'll pick up again tomorrow. Reminders still work."


async def test_iteration_cap(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([tool_use(f"t{i}", "echo", {"x": "1"})], "tool_use") for i in range(30)], settings)
    r = await loop.run(ctx, t)
    assert r.status == "capped" and len(m.calls) == 25
    assert r.text == "I hit my step limit for this request — ask me to continue if needed."


async def test_no_text_block_returns_empty_text(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([])], settings)
    r = await loop.run(ctx, t)
    assert r.status == "done" and r.text == ""


async def test_refusal(ctx, settings):
    t = start(ctx.conn)
    loop, m = make([msg([], "refusal")], settings)
    r = await loop.run(ctx, t)
    assert r.status == "refused" and r.text == "I can't help with that one."


async def test_tool_result_truncated(ctx, settings):
    async def big(ctx, inp):
        return "y" * 25000
    client = FakeClient([msg([tool_use("a", "big")], "tool_use"), msg([text("ok")])])
    loop = AgentLoop(client, Registry([Tool("big", "b", schema(), big)]), settings)
    await loop.run(ctx, start(ctx.conn))
    content = client.beta.messages.calls[1]["messages"][-1]["content"][0]["content"]
    assert content.endswith("…[truncated]") and len(content) < 20100


async def test_dangling_tool_use_is_repaired_before_next_call(ctx, settings):
    t = start(ctx.conn)
    memory.append_message(ctx.conn, t, "assistant", [tool_use("x", "echo", {"x": "1"})])
    loop, m = make([msg([text("ok")])], settings)
    await loop.run(ctx, t)
    last = m.calls[0]["messages"][-1]
    assert last["role"] == "user" and last["content"][0]["tool_use_id"] == "x" and last["content"][0]["is_error"]


async def test_retry_after_completed_run_does_not_call_api(ctx, settings):
    t = start(ctx.conn)
    memory.append_message(ctx.conn, t, "assistant", [text("already answered")])
    loop, m = make([], settings)
    r = await loop.run(ctx, t)
    assert r.text == "already answered" and m.calls == []
