"""Cancelling a question, and what an error keeps of what was read."""

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import pytest
from asking import Asking, state, table
from server import Reply
from test_ask import ASK, CANCEL, QUESTION, asking
from test_ask_waiting import locals_of

from jay_sdk import AsyncJay, Busy, Jay, JayError, _ask
from jay_sdk._reading import Cut

__all__ = ["asking"]  # the fixture


def test_a_cancel_while_the_start_is_being_refused_sends_nothing(
    asking: Asking, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def held(jay: Jay, question: str, key: str, *more: Any) -> None:
        sent.append(key)
        time.sleep(0.2)
        raise Busy("Jay holds it", "held", status=503)  # Jay's own no: nothing began

    monkeypatch.setattr(_ask, "ask", held)

    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)

        async def wait() -> None:
            await asked

        first = asyncio.ensure_future(wait())
        await asyncio.sleep(0.05)  # the start is on its way
        await asked.cancel()
        with pytest.raises(Busy):
            await first

    asyncio.run(work())
    assert len(sent) == 1


def test_a_start_whose_answer_cannot_be_used_may_have_begun_and_is_cancelled(
    asking: Asking,
) -> None:
    asking.instead["runs"] = [Reply(202, {"id": "r-1", **state(), "sets": [{}]})]

    async def work() -> None:
        asked = AsyncJay().ask(QUESTION)
        with pytest.raises(JayError):
            await asked
        await asked.cancel()

    asyncio.run(work())
    assert len(asking.stub.of(ASK)) == 2 and len(asking.stub.of(CANCEL)) == 1


def test_a_late_look_never_replaces_an_ended_run(asking: Asking) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION)
    asked.cancel()
    asking.states = [state("pending")]  # what a look that was under way brings
    asked._poll(Cut())
    assert asked._run.outcome == "cancelled"


@dataclass
class _Row:
    number: str
    total: str

    def __post_init__(self) -> None:
        raise ValueError(self.number)


@pytest.mark.parametrize(
    "pages, kind",
    [
        ([table([["SECRET-7"]])], dict),  # a row of another width
        ([table([["SECRET-7", "1"]], next="1"), table([], columns=[])], dict),
        ([table([["SECRET-7", "1"]], next="1"), {}], dict),  # the second page is none
        ([table([["SECRET-7", "1"], ["SECRET-7", "2"]])], _Row),
    ],
)
def test_no_value_is_left_in_the_frames_of_a_set_that_cannot_be_read(
    asking: Asking, pages: list[dict[str, Any]], kind: type[Any]
) -> None:
    asking.states = [state(sets=[{"n": 1, "rows": 1}])]
    asking.tables["1"] = pages
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION).rows(kind)
    assert "SECRET-7" not in locals_of(caught.value)
    asking.stub.violations.clear()  # these answers break the contract on purpose
