"""A wait of the package ends with the call that made it."""

import math
import time
from typing import Any

import pytest
from roof import Roof, page
from server import READ, Reply
from serving import Serving, serving
from tasks import Tasking, snapshot

from jay_sdk import AsyncJay, Busy, Jay, NotReady, Tool, _query, _reading, tool

BUSY = Reply(429, {"code": "busy", "message": "no"}, {"Retry-After": "30"})
SOON = Reply(429, {"code": "busy", "message": "no"}, {"Retry-After": "1"})


@tool(effect="read", returns=(), seconds=3, at_once=4)
def orders() -> str:
    """Orders."""
    try:
        Jay().query("open_orders")
    except Busy:
        return "busy"
    return "rows"


@tool(effect="read", returns=(), seconds=3, at_once=4, name="orders")
async def orders_async() -> str:
    """Orders."""
    try:
        await AsyncJay().query("open_orders")
    except Busy:
        return "busy"
    return "rows"


@pytest.mark.parametrize("made", [orders, orders_async], ids=["sync", "async"])
@pytest.mark.parametrize("reply", [BUSY, SOON], ids=["long", "short"])
def test_a_tool_sees_busy_inside_its_time(
    jay_side: Serving, made: Tool[..., Any], reply: Reply
) -> None:
    jay_side.instead["read"] = [reply] * 50
    with serving(jay_side, [made]):
        call = jay_side.queue("orders", seconds=3)
        assert jay_side.ended(call) == {"outcome": "done", "result": "busy"}


def test_four_busy_tools_leave_serve_running(jay_side: Serving) -> None:
    jay_side.instead["read"] = [BUSY] * 4
    with serving(jay_side, [orders]) as (_, thread, raised):
        calls = [jay_side.queue("orders", seconds=3) for _ in range(4)]
        for call in calls:
            assert jay_side.ended(call) == {"outcome": "done", "result": "busy"}
        later = jay_side.queue("orders", seconds=3)
        assert jay_side.ended(later) == {"outcome": "done", "result": "rows"}
        assert thread.is_alive() and not raised


def _in_a_call(seconds: float, work: Any) -> None:
    """`work` as inside a call with this much time left, which it does not outlive."""
    token = _reading.UNTIL.set(time.monotonic() + seconds)
    began = time.monotonic()
    try:
        work()
    finally:
        _reading.UNTIL.reset(token)
        assert time.monotonic() - began < seconds + 5


def test_a_line_that_stays_silent_ends_with_the_call(laptop: Roof) -> None:
    laptop.silent.add("read")
    with pytest.raises(Exception, match="no answer"):
        _in_a_call(1, lambda: Jay().query("open_orders"))


@pytest.mark.parametrize("asked", ["events", "wait", "output"])
def test_a_task_is_followed_no_longer_than_the_call(door: Tasking, asked: str) -> None:
    door.snapshots = [snapshot("working")]

    def follow() -> None:
        run = Jay().agents.run("planner", "Plan")
        if asked == "events":
            list(run.events())
        else:
            run.wait() if asked == "wait" else run.output

    with pytest.raises(NotReady):
        _in_a_call(1, follow)


def test_outside_a_call_nothing_ends_it() -> None:
    assert _reading.UNTIL.get() == math.inf


def _rows(*numbers: str) -> list[list[Any]]:
    return [[number, "1.00", "2026-12-31"] for number in numbers]


def test_a_busy_middle_page_is_asked_again_and_no_row_is_twice_or_lost(laptop: Roof) -> None:
    again = Reply(429, {"code": "busy", "message": "no"})
    laptop.instead["read"] = [
        Reply(body=page(_rows("A-1"), next="a")),
        again,
        Reply(body=page(_rows("A-2"), next="b")),
        Reply(body=page(_rows("A-3"))),
    ]
    rows = Jay().query("open_orders").rows()
    assert [row["number"] for row in rows] == ["A-1", "A-2", "A-3"]
    assert [call.body["after"] for call in laptop.stub.of(READ)] == [None, "a", "a", "b"]


def test_short_busy_waits_over_many_pages_end_at_the_bound(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    def unslept(timeout: float | None = None) -> bool:
        waits.append(timeout or 0)
        return False

    def cut() -> _reading.Cut:
        made = _reading.Cut()
        monkeypatch.setattr(made.done, "wait", unslept)
        return made

    monkeypatch.setattr(_query, "Cut", cut)
    busy = Reply(429, {"code": "busy", "message": "no"}, headers={"Retry-After": "8"})
    laptop.instead["read"] = [
        reply for n in range(20) for reply in (busy, Reply(body=page(_rows("A-1"), next=f"a{n}")))
    ]
    with pytest.raises(Busy):
        Jay().query("open_orders")
    assert waits == [8] * 11  # 88 s in all; a twelfth would pass the 90


def _slow_pages(laptop: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each page that succeeds takes longer than the whole time for waiting."""
    passed = [0.0]
    monkeypatch.setattr(_query, "_now", lambda: time.monotonic() + passed[0])
    answer = laptop.stub.reply

    def slowly(call: Any) -> Reply:
        reply = answer(call)
        if call.kind == READ and reply.status == 200:
            passed[0] += 1000
        return reply

    laptop.stub.reply = slowly


@pytest.mark.parametrize(
    "fault",
    [Reply(502, b""), Reply(429, {"code": "busy", "message": "no"})],
    ids=["restart", "busy"],
)
def test_the_time_spent_reading_is_no_time_waited(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch, fault: Reply
) -> None:
    _slow_pages(laptop, monkeypatch)
    laptop.instead["read"] = [
        Reply(body=page(_rows("A-1"), next="a")),
        fault,
        Reply(body=page(_rows("A-2"))),
    ]
    assert len(Jay().query("open_orders").rows()) == 2
