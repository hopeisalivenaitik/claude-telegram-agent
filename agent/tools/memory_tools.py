from __future__ import annotations

from agent import memory
from agent.tools import Tool, ToolContext, schema


async def remember(ctx: ToolContext, inp: dict) -> str:
    memory.append_note(ctx.conn, inp["note"])
    return "Saved to memory."


async def forget(ctx: ToolContext, inp: dict) -> str:
    n = memory.remove_note(ctx.conn, inp["fragment"])
    return f"Removed {n} note(s)."


def memory_tools() -> list[Tool]:
    return [
        Tool("remember", "Save a durable fact or preference about the owner for future conversations. "
             "Only save things that can't be looked up again.", schema(note={"type": "string"}), remember),
        Tool("forget", "Remove saved notes containing the given text.", schema(fragment={"type": "string"}), forget),
    ]
