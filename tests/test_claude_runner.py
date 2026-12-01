from datetime import datetime, timezone

import pytest
from claude_agent_sdk import (AssistantMessage, PermissionResultAllow, PermissionResultDeny, ResultMessage,
                              SystemMessage, TextBlock, ToolPermissionContext)

from agent import memory
from agent.claude_runner import CAPPED_MSG, ClaudeRunner, mcp_name
from agent.tools import Registry, Tool, ToolContext, schema

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


async def _read(ctx, inp):
    return "read ok"


async def _boom(ctx, inp):
    raise RuntimeError("nope")


TOOLS = [Tool("gh_read_file", "read", schema(path={"type": "string"}), _read),
         Tool("broken", "b", schema(), _boom),
         Tool("gh_create_issue", "write", schema(repo={"type": "string"}), _read, True, lambda i: "card")]


def result(text="done", session="s1", subtype="success", is_error=False, errors=None):
    return ResultMessage(subtype=subtype, duration_ms=1, duration_api_ms=1, is_error=is_error, num_turns=1,
                         session_id=session, result=text, errors=errors)


def init(session="s1"):
    return SystemMessage(subtype="init", data={"session_id": session})


def said(text):
    return AssistantMessage(content=[TextBlock(text)], model="opus")


class Ask:
    def __init__(self, name, inp):
        self.name, self.inp = name, inp


class FakeSDK:
    """Stands in for ClaudeSDKClient: replays a script, calling can_use_tool for Ask steps."""
    instances = []

    def __init__(self, options):
        self.options, self.prompts, self.decisions = options, [], []
        FakeSDK.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def query(self, prompt):
        self.prompts.append(prompt)

    async def receive_response(self):
        for step in FakeSDK.script:
            if isinstance(step, Ask):
                d = await self.options.can_use_tool(step.name, step.inp, ToolPermissionContext(tool_use_id="tu9"))
                self.decisions.append(d)
            else:
                yield step


class FakeApprover:
    def __init__(self, status="approved"):
        self.status, self.calls = status, []

    async def request(self, thread_id, tool_use_id, tool, inp):
        self.calls.append((thread_id, tool_use_id, tool.name, inp))
        return self.status


@pytest.fixture
def ctx(conn, settings):
    return ToolContext(conn=conn, settings=settings, now=lambda: NOW)


def runner(settings, approver=None, tmp_path=None):
    FakeSDK.instances = []
    return ClaudeRunner(Registry(TOOLS), settings, approver or FakeApprover(), client_cls=FakeSDK,
                        workdir=str(tmp_path) if tmp_path else None)


async def test_reply_text_and_session_saved_then_resumed(ctx, settings, tmp_path):
    FakeSDK.script = [init("sess-1"), said("hello"), result("hello", "sess-1")]
    r = runner(settings, tmp_path=tmp_path)
    t = memory.current_thread(ctx.conn)
    out = await r.run_turn(ctx, t, "hi")
    assert out.text == "hello" and out.status == "done"
    assert memory.get_session(ctx.conn, t) == "sess-1"
    assert FakeSDK.instances[0].options.resume is None and FakeSDK.instances[0].prompts == ["hi"]
    await r.run_turn(ctx, t, "again")
    assert FakeSDK.instances[1].options.resume == "sess-1"


async def test_options_are_locked_down(ctx, settings, tmp_path):
    FakeSDK.script = [result()]
    r = runner(settings, tmp_path=tmp_path)
    await r.run_turn(ctx, memory.current_thread(ctx.conn), "x")
    o = FakeSDK.instances[0].options
    assert o.tools == ["WebSearch", "WebFetch"]
    assert o.setting_sources == [] and o.strict_mcp_config is True and o.verbatim_prompts is True
    assert o.allowed_tools == [] and o.model == settings.model and o.cwd == str(tmp_path)
    assert "agent" in o.mcp_servers and isinstance(o.system_prompt, str) and "Asia/Kolkata" in o.system_prompt


async def test_max_turns_is_capped_message(ctx, settings):
    FakeSDK.script = [said("partial"), result(None, subtype="error_max_turns", is_error=True)]
    out = await runner(settings).run_turn(ctx, memory.current_thread(ctx.conn), "x")
    assert out.status == "capped" and CAPPED_MSG in out.text and "partial" in out.text


async def test_error_result_raises(ctx, settings):
    FakeSDK.script = [result("Claude usage limit reached", is_error=True, subtype="success")]
    with pytest.raises(RuntimeError, match="usage limit"):
        await runner(settings).run_turn(ctx, memory.current_thread(ctx.conn), "x")


async def test_no_result_raises(ctx, settings):
    FakeSDK.script = [said("hmm")]
    with pytest.raises(RuntimeError):
        await runner(settings).run_turn(ctx, memory.current_thread(ctx.conn), "x")


async def test_permissions(ctx, settings):
    ap = FakeApprover("approved")
    FakeSDK.script = [Ask("WebSearch", {"query": "q"}), Ask(mcp_name("gh_read_file"), {"path": "a"}),
                      Ask("Bash", {"command": "rm -rf /"}), Ask(mcp_name("gh_create_issue"), {"repo": "a/b"}),
                      result()]
    t = memory.current_thread(ctx.conn)
    await runner(settings, ap).run_turn(ctx, t, "x")
    d = FakeSDK.instances[0].decisions
    assert isinstance(d[0], PermissionResultAllow) and isinstance(d[1], PermissionResultAllow)
    assert isinstance(d[2], PermissionResultDeny)
    assert isinstance(d[3], PermissionResultAllow)
    assert ap.calls == [(t, "tu9", "gh_create_issue", {"repo": "a/b"})]


@pytest.mark.parametrize("status,word", [("rejected", "rejected"), ("expired", "expired"), ("auto", "new message")])
async def test_gated_denials(ctx, settings, status, word):
    FakeSDK.script = [Ask(mcp_name("gh_create_issue"), {"repo": "a/b"}), result()]
    await runner(settings, FakeApprover(status)).run_turn(ctx, memory.current_thread(ctx.conn), "x")
    d = FakeSDK.instances[0].decisions[0]
    assert isinstance(d, PermissionResultDeny) and word in d.message.lower()


async def test_mcp_tools_wrap_handlers(ctx, settings):
    r = runner(settings)
    tools = {t.name: t for t in r.mcp_tools(ctx)}
    assert set(tools) == {"gh_read_file", "broken", "gh_create_issue"}
    ok = await tools["gh_read_file"].handler({"path": "a"})
    assert ok == {"content": [{"type": "text", "text": "read ok"}]}
    bad = await tools["broken"].handler({})
    assert bad["is_error"] is True and "nope" in bad["content"][0]["text"]
