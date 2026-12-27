"""`jay.ask` over time: what ends a wait, how often Jay is asked, and what a traceback shows."""

import math
import time
import traceback
from typing import Any

import pytest
from asking import WORDS, Asking, state, steps
from server import Reply
from test_ask import ASK, LOOK, QUESTION, asking

import jay_sdk
from jay_sdk import Jay, JayError, NotReady, _ask

__all__ = ["asking"]  # the fixture


def test_past_200_steps_each_new_one_is_still_told(asking: Asking) -> None:
    old = [("read", "query_data")] * 200
    asking.states = [
        state("pending", steps=steps(*old)),
        state(steps=steps(*old[2:], ("plan", None), ("write", None), first=3)),
    ]
    told = [step.number for step in Jay().ask(QUESTION).progress()]
    assert told == list(range(1, 203))
    assert [c.query["seen"] for c in asking.stub.of(LOOK)] == ["0", "200"]


def test_a_month_away_is_a_retry_after_too(asking: Asking) -> None:
    body = {"code": "project_budget", "message": "no"}
    asking.instead["runs"] = [Reply(429, body, {"Retry-After": "2592000"})]
    with pytest.raises(jay_sdk.Busy) as caught:
        Jay().ask(QUESTION)
    assert caught.value.retry_after == 2592000


@pytest.mark.parametrize("lost", [[Reply(502, b"")] * 50, [Reply(504, b"<html>")]])
def test_a_start_that_is_never_answered_says_its_key(asking: Asking, lost: list[Reply]) -> None:
    asking.instead["runs"] = list(lost)
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION, timeout=0.2)
    key = asking.stub.of(ASK)[0].headers["idempotency-key"]
    assert f"key={key}" in str(caught.value) and "costs nothing twice" in str(caught.value)


def test_a_refusal_at_the_start_says_no_key(asking: Asking) -> None:
    asking.instead["runs"] = [Reply(403, {"code": "reading_closed", "message": "no"})]
    with pytest.raises(jay_sdk.NotAllowed) as caught:
        Jay().ask(QUESTION, key="late:1")
    assert "late:1" not in str(caught.value)


def locals_of(error: BaseException) -> str:
    """What a tool that keeps the frames' locals would print of the package's own frames."""
    shown = traceback.TracebackException.from_exception(error, capture_locals=True)
    ours = [f for f in shown.stack if "jay_sdk" in f.filename and "tests" not in f.filename]
    assert ours
    return " ".join(f"{name}={value}" for f in ours for name, value in (f.locals or {}).items())


def no_words_in(text: str) -> None:
    for word in ("Seventeen", "orders are"):
        assert word not in text


@pytest.mark.parametrize("outcome", ["unverified", "no_evidence"])
def test_no_words_in_a_traceback_or_a_repr(asking: Asking, outcome: str) -> None:
    asking.states = [state(outcome)]
    asked = Jay().ask(QUESTION)
    with pytest.raises(JayError) as caught:
        asked.answer  # noqa: B018
    no_words_in(locals_of(caught.value) + repr(asked) + repr(asked._run))


@pytest.mark.parametrize(
    "reply",
    [
        Reply(403, {"code": "reading_closed", "message": "no"}),
        Reply(202, {"id": "r-1", **state(), "sets": [{}]}),
        Reply(502, b""),
    ],
)
def test_no_question_or_words_in_the_frames_of_a_start(asking: Asking, reply: Reply) -> None:
    asking.instead["runs"] = [reply] * 50
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION, timeout=0.2)
    no_words_in(locals_of(caught.value))


def test_no_words_in_the_frames_of_a_look(asking: Asking) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION)
    asking.instead["{id}"] = [Reply(200, {"id": "r-1", **state(), "sets": [{}]})]
    with pytest.raises(JayError) as caught:
        asked.answer  # noqa: B018
    no_words_in(locals_of(caught.value))


@pytest.mark.parametrize("timeout", [float("nan"), -1, "10", None, True])
def test_a_time_that_is_none_is_refused_before_anything_is_sent(
    asking: Asking, timeout: Any
) -> None:
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION, timeout=timeout)
    assert caught.value.code == "invalid_arguments" and "timeout" in str(caught.value)
    assert asking.stub.calls == []


def test_a_time_without_end_waits_for_the_end(asking: Asking) -> None:
    asking.states = [state("pending"), state("pending"), state()]
    assert Jay().ask(QUESTION, timeout=math.inf).answer == WORDS
    assert asking.stub.of(LOOK)[0].query["wait"] == "25"


@pytest.mark.parametrize("hung", ["token", "runs"])
def test_a_start_against_a_hung_jay_ends_at_its_time(asking: Asking, hung: str) -> None:
    asking.silent.add(hung)
    before = time.monotonic()
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION, timeout=0.3)
    assert time.monotonic() - before < 6
    assert caught.value.code == "no_answer" and "key=" in str(caught.value)


def test_too_many_calls_while_it_waits_are_waited_out(asking: Asking) -> None:
    asking.states = [state("pending"), state()]
    asked = Jay().ask(QUESTION)
    body = {"code": "too_many_requests", "message": "no"}
    asking.instead["{id}"] = [Reply(429, body, {"Retry-After": "1"})]
    before = time.monotonic()
    assert asked.answer == WORDS
    assert 1 <= time.monotonic() - before < 10


def test_too_many_calls_past_the_time_is_not_ready(asking: Asking) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION, timeout=0.3)
    body = {"code": "too_many_requests", "message": "no"}
    asking.instead["{id}"] = [Reply(429, body, {"Retry-After": "60"})] * 9
    before = time.monotonic()
    with pytest.raises(NotReady):
        asked.answer  # noqa: B018
    assert time.monotonic() - before < 5


def test_looking_again_after_not_ready_is_paced(
    asking: Asking, monkeypatch: pytest.MonkeyPatch
) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION, timeout=0)
    with pytest.raises(NotReady):
        asked.answer  # noqa: B018
    monkeypatch.setattr(_ask, "PACE", 0.3)
    before = time.monotonic()
    for _ in range(3):
        with pytest.raises(NotReady):
            asked.answer  # noqa: B018
    assert time.monotonic() - before >= 0.8
