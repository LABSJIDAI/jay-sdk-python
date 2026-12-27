"""`AsyncJay.ask`: one object to await, to watch and to cancel."""

import asyncio
import sys
import threading
import time
from decimal import Decimal

import pytest
from asking import WORDS, Asking, state, steps, table
from server import refusal
from test_ask import ASK, CANCEL, LOOK, QUESTION, asking

from jay_sdk import AsyncJay, NotAllowed, NotReady, RunFailed, Step

__all__ = ["asking"]  # the fixture


def test_await_gives_itself_ended(asking: Asking) -> None:
    asking.states = [state("pending"), state(sets=[{"n": 1, "rows": 1}])]
    asking.tables["1"] = [table([["A-1", "2"]])]

    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)
        with pytest.raises(RuntimeError, match="await"):
            asked.answer  # noqa: B018
        assert asking.stub.calls == []
        ended = await asked
        assert ended is asked and (await asked) is asked
        assert asked.answer == WORDS == asked.unverified_answer
        assert await ended.rows() == [{"number": "A-1", "total": Decimal("2")}]
        assert (await AsyncJay().ask(QUESTION)).answer == WORDS
        assert QUESTION not in repr(asked) and WORDS not in repr(asked)

    asyncio.run(work())
    assert len(asking.stub.of(ASK)) == 2


def test_two_first_awaits_send_one_start(asking: Asking) -> None:
    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)

        async def wait() -> str:
            return (await asked).answer

        assert list(await asyncio.gather(wait(), wait())) == [WORDS, WORDS]

    asyncio.run(work())
    assert len(asking.stub.of(ASK)) == 1


def test_cancel_before_the_first_await_sends_nothing(asking: Asking) -> None:
    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)
        await asked.cancel()
        with pytest.raises(RunFailed, match="cancelled before it was sent") as caught:
            await asked
        assert caught.value.code == "cancelled"

    asyncio.run(work())
    assert asking.stub.calls == []


def test_cancel_after_a_refused_start_sends_nothing_more(asking: Asking) -> None:
    async def work() -> None:
        asking.instead["runs"] = [refusal(403, "reading_closed")]
        asked = AsyncJay().ask(QUESTION)
        with pytest.raises(NotAllowed):
            await asked
        await asked.cancel()

    asyncio.run(work())
    assert len(asking.stub.of(ASK)) == 1 and asking.stub.of(CANCEL) == []


def test_progress_and_cancel(asking: Asking) -> None:
    one, two = ("plan", None), ("read", "query_data")
    asking.states = [state("pending", steps=steps(one)), state("pending", steps=steps(one, two))]

    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)
        told = []
        async for step in asked.progress():
            told.append(step)
            if len(told) == 2:
                await asked.cancel()
        assert told == [Step(*one, 1), Step(*two, 2)]
        with pytest.raises(RunFailed):
            (await asked).answer  # noqa: B018

    asyncio.run(work())
    assert len(asking.stub.of(CANCEL)) == 1 and len(asking.made) == 1


def test_progress_past_200_steps(asking: Asking) -> None:
    old = [("read", "query_data")] * 200
    asking.states = [
        state("pending", steps=steps(*old)),
        state(steps=steps(*old[1:], ("write", None), first=2)),
    ]

    async def work() -> None:
        told = [step.number async for step in AsyncJay().ask(QUESTION).progress()]
        assert told == list(range(1, 202))

    asyncio.run(work())


def test_a_cancelled_await_cuts_its_line_and_leaves_the_run(asking: Asking) -> None:
    asking.states = [state("pending")]
    asking.silent.add("{id}")

    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)

        async def wait() -> None:
            await asked

        task = asyncio.create_task(wait())
        while not asking.stub.of(LOOK) and not task.done():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        asking.silent.clear()
        asking.states = [state()]
        assert (await asked).answer == WORDS

    before = time.monotonic()
    asyncio.run(work())
    assert time.monotonic() - before < 10
    if sys.platform != "win32":  # there it ends at its own time
        assert not [t for t in threading.enumerate() if t.name == "jay-sdk"]
    assert asking.stub.of(CANCEL) == [] and len(asking.made) == 1


def test_a_refusal_and_the_time_come_out_of_the_await(asking: Asking) -> None:
    async def work() -> None:
        asking.states = [state("pending")]
        with pytest.raises(NotReady):
            await AsyncJay().ask(QUESTION, timeout=0.05)
        asking.instead["runs"] = [refusal(403, "reading_closed")]
        asked = AsyncJay().ask(QUESTION)
        with pytest.raises(NotAllowed):
            await asked

    asyncio.run(work())
