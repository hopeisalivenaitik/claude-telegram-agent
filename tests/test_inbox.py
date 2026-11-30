from agent import inbox


def test_dedupe_by_source_id(conn):
    assert inbox.enqueue(conn, "user_message", {"text": "hi"}, "tg:1") is not None
    assert inbox.enqueue(conn, "user_message", {"text": "hi"}, "tg:1") is None


def test_claim_marks_processing(conn):
    inbox.enqueue(conn, "user_message", {"text": "a"}, "tg:1")
    inbox.enqueue(conn, "user_message", {"text": "b"}, "tg:2")
    rows = inbox.claim_batch(conn)
    assert [r["payload"] for r in rows] == ['{"text": "a"}', '{"text": "b"}']
    assert inbox.claim_batch(conn) == []
    statuses = {r["status"] for r in conn.execute("SELECT status FROM inbox")}
    assert statuses == {"processing"}


def test_failed_after_three_attempts(conn):
    eid = inbox.enqueue(conn, "user_message", {"text": "a"}, "tg:1")
    results = []
    for _ in range(3):
        inbox.claim_batch(conn)
        results.append(inbox.mark_failed_attempt(conn, eid, "boom"))
    assert results == [False, False, True]
    row = conn.execute("SELECT status, error FROM inbox WHERE id=?", (eid,)).fetchone()
    assert row["status"] == "failed" and row["error"] == "boom"


def test_requeue_stale(conn):
    inbox.enqueue(conn, "user_message", {"text": "a"}, "tg:1")
    inbox.claim_batch(conn)
    assert inbox.requeue_stale(conn) == 1
    assert len(inbox.claim_batch(conn)) == 1


def test_mark_done(conn):
    eid = inbox.enqueue(conn, "user_message", {"text": "a"}, "tg:1")
    inbox.claim_batch(conn)
    inbox.mark_done(conn, [eid])
    assert conn.execute("SELECT status FROM inbox").fetchone()["status"] == "done"
