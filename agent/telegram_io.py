"""Telegram I/O: outbound sending (outbox) and inbound handlers (receiver -> inbox)."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Protocol

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import NetworkError, RetryAfter
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from agent import inbox, memory, timers
from agent.config import Settings
from agent.tools.reminders import _local  # reuse formatting

log = logging.getLogger(__name__)
LIMIT = 4096

HELP = ("Hi! I'm your always-on agent.\n"
        "- Ask me anything; I can research the web.\n"
        "- \"Remind me Friday 9am to …\" sets a reminder.\n"
        "- Ask about your GitHub repos, issues and PRs; I'll ask before changing anything.\n"
        "Commands: /new (fresh conversation), /reminders, /memory")


def chunk(text: str, limit: int = LIMIT) -> list[str]:
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{cur}\n{line}" if cur else line
        if len(candidate) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = candidate
    if cur:
        parts.append(cur)
    return [p for p in parts if p]


def parse_callback(data: str) -> tuple[int, bool] | None:
    bits = (data or "").split(":")
    if len(bits) != 3 or bits[0] != "ap" or not bits[1].isdigit() or bits[2] not in ("y", "n"):
        return None
    return int(bits[1]), bits[2] == "y"


class Outbox(Protocol):
    async def typing(self) -> None: ...
    async def send(self, text: str) -> int | None: ...
    async def send_approval_card(self, approval_id: int, text: str) -> int: ...
    async def edit_card(self, message_id: int, text: str) -> None: ...


class TelegramOutbox:
    def __init__(self, bot, chat_id: int):
        self.bot, self.chat_id = bot, chat_id

    async def _retry(self, fn, *a, **kw):
        for attempt in range(3):
            try:
                return await fn(*a, **kw)
            except RetryAfter as e:
                await asyncio.sleep(float(getattr(e, "retry_after", 1)))
            except NetworkError:
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt)
        return await fn(*a, **kw)

    async def typing(self) -> None:
        try:
            await self.bot.send_chat_action(self.chat_id, ChatAction.TYPING)
        except Exception:  # cosmetic only
            pass

    async def send(self, text: str) -> int | None:
        last = None
        for part in chunk(text):
            msg = await self._retry(self.bot.send_message, self.chat_id, part, disable_web_page_preview=True)
            last = msg.message_id
        return last

    async def send_approval_card(self, approval_id: int, text: str) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Approve", callback_data=f"ap:{approval_id}:y"),
                                    InlineKeyboardButton("❌ Reject", callback_data=f"ap:{approval_id}:n")]])
        body = chunk(f"Approval needed:\n\n{text}", LIMIT - 100)[0]
        msg = await self._retry(self.bot.send_message, self.chat_id, body, reply_markup=kb)
        return msg.message_id

    async def edit_card(self, message_id: int, text: str) -> None:
        await self.bot.edit_message_text(chunk(text, LIMIT - 100)[0], chat_id=self.chat_id, message_id=message_id)


def build_application(settings: Settings, conn: sqlite3.Connection, wake: asyncio.Event,
                      approver=None) -> Application:
    app = Application.builder().token(settings.telegram_token).build()
    # owner only, and only new messages (edits must not re-run a request)
    owner = filters.User(user_id=settings.owner_telegram_id) & filters.UpdateType.MESSAGE

    async def on_text(update: Update, _: ContextTypes.DEFAULT_TYPE):
        if approver is not None:
            approver.cancel_pending()  # a new message instead of a tap skips the waiting card
        inbox.enqueue(conn, "user_message", {"text": update.effective_message.text}, f"tg:{update.update_id}")
        wake.set()

    async def on_start(update: Update, _):
        await update.effective_message.reply_text(HELP)

    async def on_new(update: Update, _):
        memory.new_thread(conn)
        await update.effective_message.reply_text("Started a fresh conversation.")

    async def on_reminders(update: Update, _):
        rows = timers.list_active(conn)
        tz = settings.owner_timezone

        class _C:  # minimal ctx for _local
            pass
        c = _C()
        c.settings = settings
        text = "\n".join(f"#{r['id']} {_local(c, r['fire_at'])}: {r['text']}" + (" (repeats)" if r["rrule"] else "")
                         for r in rows) or f"No active reminders. (timezone {tz})"
        await update.effective_message.reply_text(text)

    async def on_memory(update: Update, _):
        notes = memory.get_memory(conn, "notes") or "(nothing saved yet)"
        instr = memory.get_memory(conn, "instructions") or "(none)"
        await update.effective_message.reply_text(
            f"Standing instructions:\n{instr}\n\nWhat I remember:\n{notes}\n\n"
            "To change any of this, just tell me (e.g. \"forget that I live in Pune\", "
            "\"from now on, keep answers short\").")

    async def on_callback(update: Update, _):
        q = update.callback_query
        if q.from_user.id != settings.owner_telegram_id:
            return
        parsed = parse_callback(q.data)
        await q.answer()
        if not parsed:
            return
        aid, ok = parsed
        live = approver is not None and approver.decide(aid, ok)
        try:  # remove the buttons; the approver edits in the real outcome
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            log.debug("could not update approval card", exc_info=True)
        if not live:
            await q.message.reply_text("That approval is no longer pending.")

    app.add_handler(CommandHandler("start", on_start, filters=owner))
    app.add_handler(CommandHandler("help", on_start, filters=owner))
    app.add_handler(CommandHandler("new", on_new, filters=owner))
    app.add_handler(CommandHandler("reminders", on_reminders, filters=owner))
    app.add_handler(CommandHandler("memory", on_memory, filters=owner))
    app.add_handler(MessageHandler(owner & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(CallbackQueryHandler(on_callback, pattern=r"^ap:"))
    return app
