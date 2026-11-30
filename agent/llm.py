"""The agent loop: a manual Messages API tool loop that can pause for approval and resume later."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Literal
from zoneinfo import ZoneInfo

from agent import approvals, budget, memory
from agent.config import Settings
from agent.prompts import build_system
from agent.tools import Registry, ToolContext, truncate

log = logging.getLogger(__name__)

MAX_ITERATIONS = 25
BUDGET_MSG = "Daily budget reached — I'll pick up again tomorrow. Reminders still work."
CAPPED_MSG = "I hit my step limit for this request — ask me to continue if needed."
REFUSED_MSG = "I can't help with that one."
REJECTED = "User rejected this action; not performed."
EXPIRED = "Approval expired after 24h; not performed."
ONE_GATED = "Only one approval-gated action per turn; ask again after this one."
INTERRUPTED = "Interrupted before this tool ran; not performed."
CUT_OFF = "Response was cut off before this tool call completed; not run. Try again more concisely."
BETAS = ["server-side-fallback-2026-07-01", "thinking-binding-controls-2026-08-01"]


@dataclass
class RunResult:
    text: str
    status: Literal["done", "awaiting_approval", "budget", "capped", "refused"]
    approval_id: int | None = None


def _texts(content: list[dict]) -> str:
    return "\n".join(b["text"] for b in content if b.get("type") == "text" and b.get("text")).strip()


def _tool_result(tool_use_id: str, content: str, is_error: bool = False) -> dict:
    r = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        r["is_error"] = True
    return r


def unanswered_tool_uses(messages: list[dict]) -> list[str]:
    """IDs of client tool_use blocks in a trailing assistant message (no results follow it)."""
    if not messages or messages[-1]["role"] != "assistant" or isinstance(messages[-1]["content"], str):
        return []
    return [b["id"] for b in messages[-1]["content"] if b.get("type") == "tool_use"]


class AgentLoop:
    def __init__(self, client, registry: Registry, settings: Settings):
        self.client, self.registry, self.settings = client, registry, settings
        # frozen for the process lifetime: system/tools are part of every thinking block's bound prefix
        self._system = build_system(settings)
        self._tools = registry.api_definitions()

    def _day(self, ctx: ToolContext) -> str:
        return ctx.now().astimezone(ZoneInfo(self.settings.owner_timezone)).strftime("%Y-%m-%d")

    def _append(self, ctx, thread_id, messages, role, content):
        messages.append({"role": role, "content": content})
        memory.append_message(ctx.conn, thread_id, role, content)

    async def run(self, ctx: ToolContext, thread_id: int) -> RunResult:
        messages = memory.load_history(ctx.conn, thread_id)
        if not messages:
            return RunResult("", "done")
        if messages[-1]["role"] == "assistant":
            dangling = unanswered_tool_uses(messages)
            if not dangling:  # already answered (e.g. retry after a failed send)
                return RunResult(_texts(messages[-1]["content"]) if isinstance(messages[-1]["content"], list)
                                 else messages[-1]["content"], "done")
            pending = approvals.pending_for_thread(ctx.conn, thread_id)
            if pending is not None and pending["tool_use_id"] in dangling:
                # still waiting on the owner (e.g. the card failed to send): re-offer, don't answer it
                return RunResult("", "awaiting_approval", pending["id"])
            self._append(ctx, thread_id, messages, "user", [_tool_result(i, INTERRUPTED, True) for i in dangling])
        return await self._loop(ctx, thread_id, messages)

    async def resume_after_approval(self, ctx: ToolContext, row, approved: bool | None) -> RunResult:
        results = json.loads(row["other_results"])
        if approved:
            tool = self.registry.get(row["tool_name"])
            result = await self._execute(ctx, tool, row["tool_name"], row["tool_use_id"], json.loads(row["tool_input"]))
        else:
            result = _tool_result(row["tool_use_id"], REJECTED if approved is False else EXPIRED)
        # keep result order aligned with the original tool_use order is not required; ids carry the pairing
        memory.append_message(ctx.conn, row["thread_id"], "user", results + [result])
        return await self.run(ctx, row["thread_id"])

    async def _execute(self, ctx, tool, name, tool_use_id, inp) -> dict:
        if tool is None:
            return _tool_result(tool_use_id, f"Unknown tool: {name}", True)
        try:
            out = await tool.handler(ctx, inp)
        except Exception as e:  # tool bugs must not kill the run
            log.exception("tool %s failed", name)
            return _tool_result(tool_use_id, f"Tool error: {e}", True)
        return _tool_result(tool_use_id, truncate(out), out.startswith("Error:"))

    async def _loop(self, ctx: ToolContext, thread_id: int, messages: list[dict]) -> RunResult:
        for _ in range(MAX_ITERATIONS):
            if budget.spent_today(ctx.conn, self._day(ctx)) >= self.settings.daily_budget_usd:
                return RunResult(BUDGET_MSG, "budget")
            response = await self.client.beta.messages.create(
                model=self.settings.model,
                max_tokens=16000,
                system=self._system,
                messages=messages,
                tools=self._tools,
                cache_control={"type": "ephemeral"},
                thinking={"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
                output_config={"effort": "medium"},
                betas=BETAS,
                fallbacks="default",
            )
            dropped = getattr(response, "input_transformations", None)
            if dropped:
                log.warning("API dropped/flagged thinking blocks (history edited?): %s", dropped)
            usage = response.usage.model_dump(mode="json") if response.usage else {}
            budget.record(ctx.conn, budget.cost_of(usage), json.dumps(usage), self._day(ctx))
            content = [b.model_dump(mode="json", exclude_none=True) for b in response.content]
            self._append(ctx, thread_id, messages, "assistant", content)

            stop = response.stop_reason
            if stop == "pause_turn":
                continue
            if stop == "refusal":
                return RunResult(REFUSED_MSG, "refused")
            if stop != "tool_use":
                cut = [b["id"] for b in content if b.get("type") == "tool_use"]
                if cut:  # e.g. max_tokens mid tool call: answer it so the thread stays valid, then continue
                    self._append(ctx, thread_id, messages, "user", [_tool_result(i, CUT_OFF, True) for i in cut])
                    continue
                return RunResult(_texts(content), "done")

            results, gated = [], None
            for block in (b for b in content if b.get("type") == "tool_use"):
                tool = self.registry.get(block["name"])
                if tool is not None and tool.requires_approval:
                    if gated is None:
                        gated = block
                    else:
                        results.append(_tool_result(block["id"], ONE_GATED, True))
                    continue
                results.append(await self._execute(ctx, tool, block["name"], block["id"], block["input"]))
            if gated is not None:
                aid = approvals.create_approval(
                    ctx.conn, thread_id=thread_id, tool_use_id=gated["id"], tool_name=gated["name"],
                    tool_input=gated["input"], other_results=results, now=ctx.now())
                return RunResult(_texts(content), "awaiting_approval", aid)
            self._append(ctx, thread_id, messages, "user", results)
        return RunResult(CAPPED_MSG, "capped")
