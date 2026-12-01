"""Entry point: python -m agent.main"""
from __future__ import annotations

import asyncio
import logging

from agent import approvals, inbox
from agent.approver import Approver
from agent.claude_runner import ClaudeRunner
from agent.config import load_settings
from agent.db import connect
from agent.github_client import GitHubClient
from agent.scheduler import scheduler_loop
from agent.telegram_io import TelegramOutbox, build_application
from agent.tools import Registry, ToolContext
from agent.tools.github_tools import github_tools
from agent.tools.memory_tools import memory_tools
from agent.tools.reminders import reminder_tools
from agent.util import utcnow
from agent.worker import worker_loop

log = logging.getLogger("agent")


async def amain() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_settings()
    conn = connect(settings.db_path)
    requeued = inbox.requeue_stale(conn)
    if requeued:
        log.info("requeued %d interrupted events", requeued)
    stale = approvals.expire_all_pending(conn)
    if stale:
        log.info("expired %d approval cards left from before the restart", stale)

    github = GitHubClient(settings.github_token) if settings.github_token else None
    if not github:
        log.warning("no GitHub token (set GITHUB_TOKEN or run `gh auth login`); GitHub tools disabled")
    tools = reminder_tools() + memory_tools() + (github_tools() if github else [])
    approver = Approver(conn, timeout_s=settings.approval_timeout_minutes * 60)
    runner = ClaudeRunner(Registry(tools), settings, approver)
    ctx = ToolContext(conn=conn, settings=settings, now=utcnow, github=github)

    wake = asyncio.Event()
    wake.set()  # drain anything left from before a restart
    app = build_application(settings, conn, wake, approver)
    async with app:
        outbox = TelegramOutbox(app.bot, settings.owner_telegram_id)
        approver.outbox = outbox
        await app.start()
        await app.updater.start_polling(drop_pending_updates=False)
        log.info("agent up: model=%s tools=%d github=%s", settings.model, len(tools), bool(github))
        try:
            await asyncio.gather(worker_loop(conn, runner, ctx, outbox, wake), scheduler_loop(conn, outbox, wake))
        finally:
            await app.updater.stop()
            await app.stop()
            if github:
                await github.aclose()


def main() -> None:
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
