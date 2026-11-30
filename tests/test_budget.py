import pytest

from agent import budget


def test_cost_of():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_input_tokens": 1_000_000,
             "server_tool_use": {"web_search_requests": 2}}
    assert budget.cost_of(usage) == pytest.approx(4.0 + 2.0 + 0.2 + 0.02)


def test_cost_of_handles_none_fields():
    assert budget.cost_of({"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": None,
                           "server_tool_use": None}) == 0


def test_spent_today_sums_same_day_only(conn):
    budget.record(conn, 1.5, "a", "2026-11-30")
    budget.record(conn, 0.5, "b", "2026-11-30")
    budget.record(conn, 9.0, "c", "2026-11-29")
    assert budget.spent_today(conn, "2026-11-30") == pytest.approx(2.0)
