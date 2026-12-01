"""Runs one owner turn through Claude Code (Claude Agent SDK), using the CLI's login — no API key.

Each conversation thread maps to one Claude Code session, resumed on every turn. Our tools (reminders,
memory, GitHub) are served in-process as an MCP server. Built-in tools are limited to WebSearch/WebFetch,
filesystem settings are not loaded, and every tool call goes through `_can_use_tool`, which asks the owner
before any approval-gated (write) tool runs.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Literal

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, PermissionResultAllow,
                              PermissionResultDeny, ResultMessage, SdkMcpTool, SystemMessage, TextBlock,
                              create_sdk_mcp_server)

from agent import memory
from agent.config import Settings
from agent.prompts import build_system
from agent.tools import Registry, ToolContext, truncate

log = logging.getLogger(__name__)

SERVER = "agent"
BUILTIN_TOOLS = ["WebSearch", "WebFetch"]
MAX_TURNS = 30
CAPPED_MSG = "I hit my step limit for this request — ask me to continue if needed."
DENIALS = {
    "rejected": "The owner rejected this action; it was not performed. Do not retry unless they ask again.",
    "expired": "The approval request expired without an answer; not performed. Do not retry unless asked.",
    "auto": "The owner sent a new message instead of approving; not performed. Their new message comes next.",
}


def mcp_name(tool_name: str) -> str:
    return f"mcp__{SERVER}__{tool_name}"


@dataclass
class RunResult:
    text: str
    status: Literal["done", "capped"]


class ClaudeRunner:
    def __init__(self, registry: Registry, settings: Settings, approver, client_cls=ClaudeSDKClient,
                 workdir: str | None = None):
        self.registry, self.settings, self.approver, self.client_cls = registry, settings, approver, client_cls
        # Sessions are stored per working directory, so it must stay fixed; keep it away from the code.
        self.workdir = workdir or os.path.join(os.path.dirname(os.path.abspath(settings.db_path)), "claude-home")
        os.makedirs(self.workdir, exist_ok=True)
        self._system = build_system(settings)

    def mcp_tools(self, ctx: ToolContext) -> list[SdkMcpTool]:
        def wrap(tool):
            async def handler(args: dict) -> dict:
                try:
                    out = await tool.handler(ctx, args)
                except Exception as e:  # report to Claude instead of failing the run
                    log.warning("tool %s failed: %s", tool.name, e)
                    return {"content": [{"type": "text", "text": f"Error: {e}"}], "is_error": True}
                return {"content": [{"type": "text", "text": truncate(out)}]}
            return SdkMcpTool(name=tool.name, description=tool.description, input_schema=tool.input_schema,
                              handler=handler)
        return [wrap(t) for t in self.registry.all()]

    def options(self, ctx: ToolContext, thread_id: int, session_id: str | None) -> ClaudeAgentOptions:
        async def can_use_tool(name: str, inp: dict, perm_ctx) -> PermissionResultAllow | PermissionResultDeny:
            if name in BUILTIN_TOOLS:
                return PermissionResultAllow()
            tool = self.registry.get(name[len(mcp_name("")):]) if name.startswith(mcp_name("")) else None
            if tool is None:
                log.warning("denied unexpected tool %s", name)
                return PermissionResultDeny(message=f"{name} is not available here.")
            if not tool.requires_approval:
                return PermissionResultAllow()
            status = await self.approver.request(thread_id, perm_ctx.tool_use_id, tool, inp)
            if status == "approved":
                return PermissionResultAllow()
            return PermissionResultDeny(message=DENIALS[status])

        return ClaudeAgentOptions(
            system_prompt=self._system,
            model=self.settings.model or None,
            tools=list(BUILTIN_TOOLS),
            allowed_tools=[],  # every call goes through can_use_tool
            can_use_tool=can_use_tool,
            mcp_servers={SERVER: create_sdk_mcp_server(SERVER, tools=self.mcp_tools(ctx))},
            strict_mcp_config=True,
            setting_sources=[],  # don't load CLAUDE.md, hooks or settings from disk
            verbatim_prompts=True,  # owner text is never expanded (no @file reads, no slash commands)
            resume=session_id,
            max_turns=MAX_TURNS,
            cwd=self.workdir,
        )

    async def run_turn(self, ctx: ToolContext, thread_id: int, prompt: str) -> RunResult:
        session = memory.get_session(ctx.conn, thread_id)
        texts: list[str] = []
        result: ResultMessage | None = None
        async with self.client_cls(options=self.options(ctx, thread_id, session)) as client:
            await client.query(prompt)
            async for m in client.receive_response():
                sid = m.data.get("session_id") if isinstance(m, SystemMessage) else getattr(m, "session_id", None)
                if sid and sid != session:  # save at once so a retry after a crash resumes the same session
                    memory.set_session(ctx.conn, thread_id, sid)
                    session = sid
                if isinstance(m, AssistantMessage) and m.parent_tool_use_id is None:
                    texts += [b.text for b in m.content if isinstance(b, TextBlock) and b.text.strip()]
                elif isinstance(m, ResultMessage):
                    result = m
        if result is None:
            raise RuntimeError("Claude stopped without finishing the reply.")
        if result.subtype == "error_max_turns":
            return RunResult("\n\n".join(texts + [CAPPED_MSG]), "capped")
        if result.is_error:
            detail = result.result or "; ".join(result.errors or []) or result.subtype
            raise RuntimeError(f"Claude error: {detail}")
        return RunResult((result.result or (texts[-1] if texts else "")).strip(), "done")
