from __future__ import annotations

from agent import memory
from agent.tools import Tool, ToolContext, schema


async def remember(ctx: ToolContext, inp: dict) -> str:
    memory.append_note(ctx.conn, inp["note"])
    return "Saved to memory."


async def forget(ctx: ToolContext, inp: dict) -> str:
    n = memory.remove_note(ctx.conn, inp["fragment"])
    return f"Removed {n} note(s)."


async def add_instruction(ctx: ToolContext, inp: dict) -> str:
    memory.append_note(ctx.conn, inp["instruction"], key="instructions")
    return "Standing instruction saved."


async def remove_instruction(ctx: ToolContext, inp: dict) -> str:
    n = memory.remove_note(ctx.conn, inp["fragment"], key="instructions")
    return f"Removed {n} instruction(s)."


def memory_tools() -> list[Tool]:
    return [
        Tool("remember", "Save a durable fact or preference about the owner for future conversations. "
             "Only save things that can't be looked up again.", schema(note={"type": "string"}), remember),
        Tool("forget", "Remove saved notes containing the given text.", schema(fragment={"type": "string"}), forget),
        Tool("add_instruction", "Save a standing instruction from the owner about how you should behave "
             "(e.g. 'always reply in English', 'keep answers under 100 words').",
             schema(instruction={"type": "string"}), add_instruction),
        Tool("remove_instruction", "Remove standing instructions containing the given text.",
             schema(fragment={"type": "string"}), remove_instruction),
    ]
