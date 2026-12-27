"""`AsyncJay`: the same calls over threads."""

import asyncio
import sys
import threading
import time

import pytest
from paired import pair
from roof import Roof
from server import READ, Call, Reply, good

from jay_sdk import AsyncJay, Jay, JayError


def public(of: type) -> set[str]:
    return {name for name in dir(of) if not name.startswith("_")}


def test_async_has_every_method() -> None:
    assert public(Jay) <= public(AsyncJay)


def test_async_reads_and_reports(roof: Roof) -> None:
    pair(roof)

    async def work() -> None:
        jay = AsyncJay(report_key="jrp_a_bbbbbbbbbbbb")
        assert [q.key for q in await jay.queries()] == ["open_orders"]
        assert (await jay.query("open_orders")).rows()
        async with jay.track("finance__night") as run:
            run.note("done")

    access = roof.stub.reply
    roof.stub.reply = lambda call: good(call) if call.kind in ("start", "end") else access(call)
    asyncio.run(work())
    [end] = roof.stub.of("end")
    assert end.body["told"] == {"note": "done"}


def test_a_cancelled_one_cuts_its_line(roof: Roof) -> None:
    pair(roof)
    roof.silent.add("read")

    async def work() -> None:
        task = asyncio.create_task(AsyncJay().query("open_orders"))
        while not roof.stub.of(READ):
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    before = time.monotonic()
    asyncio.run(work())  # it waits for its threads, so the line was cut if this returns soon
    assert time.monotonic() - before < 10
    if sys.platform != "win32":  # there it ends at its own time
        assert not [t for t in threading.enumerate() if t.name == "jay-sdk"]


def test_a_refusal_comes_out_of_the_await(roof: Roof) -> None:
    pair(roof, "one")
    pair(roof, "two")

    async def work() -> None:
        with pytest.raises(JayError, match="one, two"):
            await AsyncJay().query("open_orders")

    asyncio.run(work())


def test_a_track_cancelled_while_it_starts_is_ended(roof: Roof) -> None:
    started = threading.Event()

    def slow(call: Call) -> Reply:
        if call.kind == "start":
            started.set()
            time.sleep(0.3)
        return good(call)

    roof.stub.reply = slow

    async def work() -> None:
        async def run() -> None:
            async with AsyncJay(report_key="jrp_a_bbbbbbbbbbbb").track("finance__night"):
                pytest.fail("the body ran")

        task = asyncio.create_task(run())
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(work())
    [end] = roof.stub.of("end")
    assert end.body["outcome"] == "failed"


def test_a_task_cancelled_while_its_token_is_asked_cuts_that_line(roof: Roof) -> None:
    pair(roof)
    roof.silent.add("token")

    async def work() -> None:
        task = asyncio.create_task(AsyncJay().query("open_orders"))
        while not roof.stub.of("POST /sdk/v1/token"):
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    before = time.monotonic()
    asyncio.run(work())
    assert time.monotonic() - before < 10
    if sys.platform != "win32":  # there it ends at its own time
        assert not [t for t in threading.enumerate() if t.name == "jay-sdk"]


def test_async_work_without_a_report_key_does_not_begin(roof: Roof) -> None:
    pair(roof)

    async def work() -> None:
        with pytest.raises(ValueError, match="JAY_REPORT_KEY"):
            async with AsyncJay().track("finance__night"):
                pytest.fail("the body ran")

    asyncio.run(work())
