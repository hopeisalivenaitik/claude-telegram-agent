from agent import memory


def test_get_missing_is_empty(conn):
    assert memory.get_memory(conn, "notes") == ""


def test_notes_append_and_remove(conn):
    memory.append_note(conn, "prefers short answers")
    memory.append_note(conn, "lives in Pune")
    assert memory.get_memory(conn, "notes") == "- prefers short answers\n- lives in Pune"
    assert memory.remove_note(conn, "Pune") == 1
    assert memory.get_memory(conn, "notes") == "- prefers short answers"


def test_current_and_new_thread(conn):
    t1 = memory.current_thread(conn)
    assert memory.current_thread(conn) == t1
    t2 = memory.new_thread(conn)
    assert t2 != t1 and memory.current_thread(conn) == t2


def _tool_use():
    return [{"type": "tool_use", "id": "tu1", "name": "x", "input": {}}]


def _tool_result():
    return [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]


def test_history_window_skips_orphan_tool_result(conn):
    t = memory.current_thread(conn)
    msgs = [("user", "q1"), ("assistant", _tool_use()), ("user", _tool_result()),
            ("assistant", [{"type": "text", "text": "a1"}]), ("user", "q2"),
            ("assistant", [{"type": "text", "text": "a2"}])]
    for role, content in msgs:
        memory.append_message(conn, t, role, content)
    # window [tool_result, a1, q2, a2] starts mid-exchange -> extended back to q1 (never dropped forward)
    hist = memory.load_history(conn, t, limit=4)
    assert hist[0] == {"role": "user", "content": "q1"} and len(hist) == 6
    assert memory.load_history(conn, t, limit=2)[0] == {"role": "user", "content": "q2"}
    full = memory.load_history(conn, t, limit=100)
    assert len(full) == 6 and full[1]["content"] == _tool_use()
