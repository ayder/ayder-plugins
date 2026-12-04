"""Spec §2.1: a deadline message names its limit, the value and the
parameter that raises it, and what the call was waiting for, whichever
timer fires first. No browser: run_call alone."""
import asyncio

import pytest

import zendriver_tools_state as state


@pytest.fixture(autouse=True)
def loop():
    yield
    state.reset_for_test()


def test_deadline_names_timeout_seconds_and_what_was_awaited():
    async def work(ctx):
        state.waiting("selector '#late' not found")
        await asyncio.sleep(5)
    with pytest.raises(state.DeadlineExpired) as e:
        state.run_call(work, timeout_s=1)
    assert state.deadline_message(e.value) == (
        "browser call exceeded its deadline (timeout_seconds=1): selector "
        "'#late' not found. Raise timeout_seconds to wait longer.")


def test_a_raised_detail_is_kept():
    async def work(ctx):
        raise state.DeadlineExpired("page did not load")
    with pytest.raises(state.DeadlineExpired) as e:
        state.run_call(work, timeout_s=3)
    assert state.deadline_message(e.value) == (
        "browser call exceeded its deadline (timeout_seconds=3): page did "
        "not load. Raise timeout_seconds to wait longer.")


def test_no_tool_has_a_fixed_deadline():
    """Every run_call in the tools takes the tool's timeout_seconds."""
    import inspect
    import browser_tools
    src = inspect.getsource(browser_tools)
    assert "limit=None" not in src
    assert "timeout_s=10" not in src and "timeout_s=30" not in src
