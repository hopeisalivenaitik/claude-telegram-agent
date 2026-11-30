"""Tool abstraction and registry. New workflows = new modules exporting list[Tool]."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

from agent.config import Settings

SERVER_TOOLS = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 8},
    {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 8},
]


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    settings: Settings
    now: Callable[[], datetime]
    github: Any = None  # agent.github_client.GitHubClient | None


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[ToolContext, dict], Awaitable[str]]
    requires_approval: bool = False
    describe: Callable[[dict], str] | None = None


def schema(**props: dict) -> dict:
    """Strict object schema: every property required (optional ones use nullable types)."""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


class Registry:
    def __init__(self, tools: list[Tool]):
        self._tools = {t.name: t for t in tools}

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def api_definitions(self) -> list[dict]:
        custom = [{"name": t.name, "description": t.description, "input_schema": t.input_schema, "strict": True}
                  for t in self._tools.values()]
        return SERVER_TOOLS + custom


MAX_RESULT_CHARS = 20000
TRUNC_MARK = "\n…[truncated]"


def truncate(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + TRUNC_MARK
