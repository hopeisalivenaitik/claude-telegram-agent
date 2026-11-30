from agent.telegram_io import chunk, parse_callback


def test_chunk_short_text_single():
    assert chunk("hello") == ["hello"]


def test_chunk_respects_limit_and_newlines():
    text = "\n".join(["a" * 30] * 10)  # 309 chars
    parts = chunk(text, limit=100)
    assert all(len(p) <= 100 for p in parts)
    assert all(not p.startswith("\n") for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_chunk_hard_splits_long_line():
    parts = chunk("x" * 250, limit=100)
    assert [len(p) for p in parts] == [100, 100, 50]


def test_chunk_empty():
    assert chunk("") == []


def test_parse_callback():
    assert parse_callback("ap:12:y") == (12, True)
    assert parse_callback("ap:12:n") == (12, False)
    assert parse_callback("junk") is None
    assert parse_callback("ap:x:y") is None


def test_build_application_filters_owner(conn, settings):
    import asyncio
    from telegram.ext import MessageHandler

    from agent.telegram_io import build_application
    app = build_application(settings, conn, asyncio.Event())
    handlers = app.handlers[0]
    assert len(handlers) == 7
    from datetime import datetime

    from telegram import Chat, Message, MessageEntity, Update, User

    def upd(uid, text="hi"):
        u = User(uid, "x", False)
        ents = [MessageEntity("bot_command", 0, len(text))] if text.startswith("/") else None
        m = Message(1, datetime.now(), Chat(uid, "private"), from_user=u, text=text, entities=ents)
        return Update(1, message=m)

    for h in handlers:
        if isinstance(h, MessageHandler):
            assert h.check_update(upd(42)) and not h.check_update(upd(7))
        else:
            if hasattr(h, "commands"):  # command matching needs a live bot; check the owner filter itself
                assert h.filters.check_update(upd(42)) and not h.filters.check_update(upd(7))
