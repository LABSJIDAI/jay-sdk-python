"""`jay.ask`: words only when every figure was found."""

import dataclasses
import pickle
import time
from decimal import Decimal
from typing import Any

import pytest
from asking import WORDS, Asking, state, steps, table
from issuer import Issuer
from paired import pair
from server import RUNS_CONTRACT, Reply, Stub

import jay_sdk
from jay_sdk import (
    ApprovalRequired,
    ClosedKinds,
    Jay,
    JayError,
    NoEvidence,
    NotReady,
    NotWhole,
    Refused,
    RunFailed,
    Step,
    UnverifiedAnswer,
    _access,
    _ask,
    _client,
    _reading,
)
from jay_sdk._client import Answer, call

ASK, LOOK = "POST /sdk/v1/runs", "GET /sdk/v1/runs/{id}"
ROWS, CANCEL = "GET /sdk/v1/runs/{id}/rows", "POST /sdk/v1/runs/{id}/cancel"
QUESTION = "Which of this week's orders are late?"


@pytest.fixture
def asking(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Asking:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    monkeypatch.setattr(_ask, "PACE", 0.01)
    door = Asking(stub, issuer)
    pair(door)
    return door


def unsaid(error: BaseException) -> None:
    said = f"{error} {error!r} {vars(error)} {error.args}"
    for word in (WORDS, "Seventeen", QUESTION, "orders are"):
        assert word not in said
    assert error.__context__ is None and error.__cause__ is None
    assert str(pickle.loads(pickle.dumps(error))) == str(error)


def test_an_answered_question(asking: Asking) -> None:
    asking.states = [state("pending"), state()]
    asked = Jay().ask(QUESTION)
    assert asked.answer == WORDS == asked.unverified_answer
    [start] = asking.stub.of(ASK)
    assert start.body == {"question": QUESTION}
    assert len(start.headers["idempotency-key"]) == 32
    assert [c.query for c in asking.stub.of(LOOK)] == [{"wait": "25", "seen": "0"}] * 2
    assert QUESTION not in repr(asked) and WORDS not in repr(asked)


def test_a_run_that_is_there_and_ended_is_not_asked_after(asking: Asking) -> None:
    assert Jay().ask(QUESTION).answer == WORDS
    assert asking.stub.of(LOOK) == []


@pytest.mark.parametrize(
    "outcome, more, error, code, words",
    [
        ("unverified", {}, UnverifiedAnswer, "unverified", True),
        ("no_evidence", {}, NoEvidence, "no_evidence", True),
        ("approval_required", {}, ApprovalRequired, "approval_required", False),
        ("refused", {"kinds": ["salary"]}, ClosedKinds, "refused", False),
        ("refused", {}, ClosedKinds, "refused", False),
        ("cancelled", {}, RunFailed, "cancelled", False),
        ("failed", {"code": "model_down"}, RunFailed, "model_down", False),
        ("failed", {"code": WORDS}, RunFailed, "failed", False),
        ("second_guessed", {}, RunFailed, "second_guessed", False),
    ],
)
def test_every_other_outcome_has_its_error_and_no_words(
    asking: Asking,
    outcome: str,
    more: dict[str, Any],
    error: type[JayError],
    code: str,
    words: bool,
) -> None:
    # words the door should not have sent stay unread all the same
    asking.states = [state(outcome, **{"answer": WORDS, **more})]
    if outcome == "second_guessed":  # the contract has no such outcome, yet
        now = {"id": "r-1", **asking.states[0]}
        asking.instead["runs"] = [Reply(202, now)]
    asked = Jay().ask(QUESTION)
    with pytest.raises(error) as caught:
        asked.answer  # noqa: B018
    assert caught.value.code == code
    unsaid(caught.value)
    if isinstance(caught.value, ClosedKinds):
        assert isinstance(caught.value, Refused)
        assert caught.value.kinds == tuple(more.get("kinds", ()))
    if words:
        assert asked.unverified_answer == WORDS
    else:
        with pytest.raises(error) as caught:
            asked.unverified_answer  # noqa: B018
        unsaid(caught.value)
    if outcome != "unverified":
        with pytest.raises(error) as caught:
            asked.rows()
        unsaid(caught.value)
        assert asking.stub.of(ROWS) == []
    assert WORDS not in repr(asked)


def test_progress_tells_each_step_once_and_no_words(asking: Asking) -> None:
    one, two, three = ("plan", None), ("read", "query_data"), ("brand_new", "new_tool")
    asking.states = [
        state("pending", steps=steps(one)),
        state("pending", steps=steps(one)),
        state("pending", steps=steps(one, two)),
        state(steps=steps(one, two, three)),
    ]
    told = list(Jay().ask(QUESTION).progress())
    assert told == [Step(*one, 1), Step(*two, 2), Step(*three, 3)]
    assert [c.query["seen"] for c in asking.stub.of(LOOK)] == ["0", "1", "1", "2"]


def test_the_line_waits_longer_than_jay_does(
    asking: Asking, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []

    def watched(url: str, **asked: Any) -> Any:
        if "wait=25" in url:
            waited.append(asked["wait"])
        return call(url, **asked)

    monkeypatch.setattr(_client, "call", watched)
    asking.states = [state("pending"), state()]
    assert Jay().ask(QUESTION).answer
    assert waited and min(waited) > 25


def test_waiting_for_a_run_asks_after_that_run_alone(asking: Asking) -> None:
    asking.states = [state("pending"), state()]
    assert Jay().ask(QUESTION).answer
    asked = [call.kind for call in asking.stub.calls if "/sdk/v1/runs" in call.kind]
    assert asked == [ASK, LOOK, LOOK]


def test_an_ask_waits_no_longer_than_the_call(asking: Asking) -> None:
    asking.states = [state("pending")]
    token = _reading.UNTIL.set(time.monotonic() + 1)
    began = time.monotonic()
    try:
        with pytest.raises(NotReady):
            _ = Jay().ask(QUESTION).answer
    finally:
        _reading.UNTIL.reset(token)
    assert time.monotonic() - began < 6


def test_time_over_leaves_the_run_and_the_same_key_finds_it(asking: Asking) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION, key="late-orders:2026-12-25", timeout=0.05)
    with pytest.raises(NotReady) as caught:
        asked.answer  # noqa: B018
    [(_, run_id)] = asking.made.values()
    assert caught.value.run_id == run_id and caught.value.code == "not_ready"
    assert run_id in str(caught.value) and "goes on" in str(caught.value)
    assert "same key" in str(caught.value) and "late-orders" not in str(caught.value)
    unsaid(caught.value)
    assert asking.stub.of(CANCEL) == []
    asking.states = [state()]
    assert Jay().ask(QUESTION, key="late-orders:2026-12-25").answer == WORDS
    assert asked.answer == WORDS  # one more look, after its time too
    assert len(asking.made) == 1


@pytest.mark.parametrize("key", ["", "a b", "a/b", "é", "x" * 65, "a\n", 7])
def test_a_key_that_is_none_is_refused_before_the_call(asking: Asking, key: Any) -> None:
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION, key=key)
    assert caught.value.code == "invalid_arguments"
    assert asking.stub.calls == []


@pytest.mark.parametrize(
    "lost",
    [
        {"runs": [Reply(502, b"<html>")]},
        {"{id}": [Reply(502, b""), Reply(503, {"code": "unavailable", "message": "no"})]},
        {"{id}": [Reply(200, b'{"id"', more=100, short=True)]},
    ],
)
def test_a_restart_of_jay_gives_one_run_and_one_answer(
    asking: Asking, lost: dict[str, list[Reply]]
) -> None:
    asking.states = [state("pending"), state()]
    asking.instead = {name: list(replies) for name, replies in lost.items()}
    assert Jay().ask(QUESTION).answer == WORDS
    assert len(asking.made) == 1


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_a_dropped_line_is_asked_again(
    asking: Asking, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    dropped = [True]

    def once(url: str, **asked: Any) -> Any:
        if "/sdk/v1/runs" in url and asked["method"] == method and dropped:
            call(url, **asked)  # Jay took it, and its answer was lost
            dropped.pop()
            return Answer(why="RemoteDisconnected")
        return call(url, **asked)

    monkeypatch.setattr(_client, "call", once)
    asking.states = [state("pending"), state()]
    assert Jay().ask(QUESTION).answer == WORDS
    assert len(asking.made) == 1 and not dropped


def test_a_token_that_ends_in_a_long_wait_is_got_again_once(asking: Asking) -> None:
    asking.states = [state("pending"), state()]
    asked = Jay().ask(QUESTION)
    asking.tokens.clear()
    assert asked.answer == WORDS
    assert len(asking.stub.of("POST /sdk/v1/token")) == 2 and len(asking.made) == 1


@pytest.mark.parametrize(
    "status, code, kind",
    [
        (403, "reading_closed", "NotAllowed"),
        (403, "needs_real_data", "NotAllowed"),
        (403, "sum_not_set", "NotAllowed"),
        (403, "whole_rows_not_said", "NotAllowed"),
        (409, "idempotency_conflict", "Refused"),
        (429, "project_budget", "Busy"),
        (429, "busy", "Busy"),
        (503, "held", "Busy"),
    ],
)
def test_what_the_door_refuses_at_the_start(
    asking: Asking, status: int, code: str, kind: str
) -> None:
    body = {"code": code, "message": "no", "until": "2027-01-01T00:00:00+00:00"}
    asking.instead["runs"] = [Reply(status, body, {"Retry-After": "9"})]
    with pytest.raises(getattr(jay_sdk, kind)) as caught:
        Jay().ask(QUESTION)
    assert caught.value.code == code and len(asking.stub.of(ASK)) == 1
    unsaid(caught.value)
    if code == "project_budget":
        assert "2027-01-01T00:00:00+00:00" in str(caught.value)
    if code == "needs_real_data":
        assert "FakeJay" in str(caught.value)


@pytest.mark.parametrize("code", sorted(RUNS_CONTRACT["codes"]))
def test_every_code_of_the_runs_contract_has_a_sentence(code: str) -> None:
    assert _access.SAY.get(code)


@dataclasses.dataclass
class Late:
    number: str
    total: Decimal


def test_rows_of_the_one_set_are_read_as_a_querys(asking: Asking) -> None:
    asking.states = [state(sets=[{"n": 1, "rows": 2}])]
    asking.tables["1"] = [table([["A-1", "10.50"]], next="1"), table([["A-2", 0.1]])]
    asked = Jay().ask(QUESTION)
    assert asked.rows(Late) == [Late("A-1", Decimal("10.50")), Late("A-2", Decimal("0.1"))]
    assert [c.query for c in asking.stub.of(ROWS)] == [{"set": "1"}, {"set": "1", "after": "1"}]


@pytest.mark.parametrize("outcome", ["answered", "unverified"])
def test_two_sets_and_none_named(asking: Asking, outcome: str) -> None:
    asking.states = [state(outcome, sets=[{"n": 1, "rows": 3}, {"n": 2, "rows": None}])]
    asking.tables["2"] = [table([["B-1", "1"]], whole=False, why_part="rows")]
    asked = Jay().ask(QUESTION)
    with pytest.raises(ValueError, match=r"set=.*1 \(3 rows\), 2"):
        asked.rows()
    with pytest.raises(ValueError, match="set="):
        asked.rows(set=3)
    with pytest.raises(NotWhole):
        asked.rows(set=2)
    assert asked.rows(set=2, part=True) == [{"number": "B-1", "total": Decimal("1")}]


def test_no_set_is_no_rows(asking: Asking) -> None:
    assert Jay().ask(QUESTION).rows() == []
    assert asking.stub.of(ROWS) == []


def test_rows_of_kinds_that_may_not_go(asking: Asking) -> None:
    asking.states = [state(sets=[{"n": 1, "rows": 1}])]
    body = {"code": "closed_kinds", "message": "no", "kinds": ["salary"]}
    asking.instead["rows"] = [Reply(403, body)]
    with pytest.raises(ClosedKinds):
        Jay().ask(QUESTION).rows()


def test_cancel(asking: Asking) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION)
    asked.cancel()
    assert len(asking.stub.of(CANCEL)) == 1
    with pytest.raises(RunFailed, match="cancelled"):
        asked.answer  # noqa: B018


@pytest.mark.parametrize(
    "wrong", [{"steps": None}, {"sets": [{}]}, {"answer": 7}, {"state": None}, {"kinds": 7}]
)
def test_a_run_that_has_not_its_form_is_a_bad_answer(asking: Asking, wrong: dict[str, Any]) -> None:
    asking.instead["runs"] = [Reply(202, {"id": "r-1", **state(), **wrong})]
    with pytest.raises(JayError) as caught:
        Jay().ask(QUESTION)
    assert caught.value.code == "bad_answer"
    unsaid(caught.value)


def test_nothing_of_a_question_is_logged(asking: Asking, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    asking.states = [state("pending"), state()]
    assert Jay().ask(QUESTION).answer
    assert QUESTION not in caplog.text and WORDS not in caplog.text


def test_jay_away_until_the_time_is_over_is_not_ready(asking: Asking) -> None:
    asking.states = [state("pending")]
    asked = Jay().ask(QUESTION, timeout=0.3)
    asking.instead["{id}"] = [Reply(502, b"")] * 50
    before = time.monotonic()
    with pytest.raises(NotReady):
        asked.answer  # noqa: B018
    assert time.monotonic() - before < 5  # the pauses between tries stop at the time


def test_looks_that_come_back_at_once_are_paced(
    asking: Asking, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_ask, "PACE", 0.2)
    asking.states = [state("pending")]
    with pytest.raises(NotReady):
        Jay().ask(QUESTION, timeout=0.5).answer  # noqa: B018
    assert len(asking.stub.of(LOOK)) <= 5


@pytest.mark.parametrize(
    ("more", "words"),
    [
        (
            {"kinds": ["salary"]},
            "salary.*or the company's own check held the answer|"
            "company's own check held the answer.*salary",
        ),
        ({"code": "policy_refused"}, "keeps? .* from every model"),
    ],
)
def test_a_refusal_says_which_rule_it_may_be(
    asking: Asking, more: dict[str, Any], words: str
) -> None:
    asking.states = [state("refused", **more)]
    with pytest.raises(ClosedKinds, match=words):
        _ = Jay().ask(QUESTION).answer
