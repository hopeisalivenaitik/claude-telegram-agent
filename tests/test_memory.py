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


def test_session_per_thread(conn):
    t1 = memory.current_thread(conn)
    assert memory.get_session(conn, t1) is None
    memory.set_session(conn, t1, "abc")
    assert memory.get_session(conn, t1) == "abc"
    t2 = memory.new_thread(conn)
    assert memory.get_session(conn, t2) is None
