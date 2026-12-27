"""What `serve` waits out, what ends it, and the times it keeps."""

import threading
import time
from collections.abc import Iterator

import pytest
from cli import until
from server import Reply
from serving import Serving, serving

from jay_sdk import Jay, JayError, _access, _serve, _session, tool

PAGE = b"<html>blocked by your firewall</html>"


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_serve, "SPREAD", 0.01)
    monkeypatch.setattr(_serve, "ASK_AGAIN", 0.05, raising=False)


@pytest.fixture
def release() -> Iterator[threading.Event]:
    event = threading.Event()
    yield event
    event.set()


@tool(effect="read", returns=())
def quick() -> str:
    """Answers at once."""
    return "ok"


def answered(roof: Serving) -> None:
    assert roof.ended(roof.queue("quick"))["result"] == "ok"


def refusal(status: int, code: str, after: int | None = None) -> Reply:
    headers = {} if after is None else {"Retry-After": str(after)}
    return Reply(status, {"code": code, "message": "no"}, headers=headers)


@pytest.mark.parametrize("status", [403, 404, 408, 200])
def test_a_page_of_a_proxy_is_waited_out_once_jay_has_let_it_in(
    jay_side: Serving, status: int
) -> None:
    with serving(jay_side, [quick]):
        answered(jay_side)
        jay_side.instead["claim"] = [Reply(status, PAGE)] * 3
        until(lambda: not jay_side.instead["claim"])
        answered(jay_side)


@pytest.mark.parametrize("status", [403, 200])
def test_a_page_at_the_very_start_is_told_aloud(jay_side: Serving, status: int) -> None:
    jay_side.instead["tools"] = [Reply(status, PAGE)]
    said = pytest.raises(JayError, match=f"status {status}")
    with said, serving(jay_side, [quick]) as (_, _thread, raised):
        until(lambda: raised)


@pytest.mark.parametrize("code", ["stopped", "licence_ended", "sdk_off", "limited_reach"])
@pytest.mark.parametrize("route", ["tools", "claim", "token"])
def test_it_stays_while_jay_does_not_let_it_in_and_says_it_once(
    jay_side: Serving, code: str, route: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", "jay_sdk")
    jay_side.instead[route] = [refusal(403, code)] * 3
    with serving(jay_side, [quick]):
        until(lambda: not jay_side.instead[route])
        answered(jay_side)
        until(lambda: "lets this machine in again" in caplog.text)
    assert caplog.text.count("asking once a minute") == 1
    assert caplog.text.count("lets this machine in again") == 1


@pytest.mark.parametrize(
    "code", ["machine_closed", "project_closed", "action_refused", "environment_refused"]
)
def test_it_leaves_where_a_person_is_needed_here(jay_side: Serving, code: str) -> None:
    with pytest.raises(JayError) as caught, serving(jay_side, [quick]) as (_, _thread, raised):
        answered(jay_side)
        jay_side.instead["claim"] = [refusal(403, code)]
        until(lambda: raised)
    assert caught.value.code == code


def test_after_another_copy_it_declares_again(jay_side: Serving) -> None:
    with serving(jay_side, [quick]):
        answered(jay_side)
        jay_side.instead["claim"] = [refusal(409, "another_copy")]
        until(lambda: len(jay_side.declared) == 2)


@pytest.mark.parametrize("late", [False, True], ids=["done", "timed_out"])
def test_an_end_that_meets_a_503_past_the_calls_time_is_sent_again(
    jay_side: Serving, release: threading.Event, late: bool
) -> None:
    @tool(effect="read", returns=())
    def wait() -> str:
        """Waits."""
        release.wait(20 if late else 0.15)
        return "ok"

    jay_side.instead["end"] = [refusal(503, "unavailable", after=1)]
    call = jay_side.queue("wait", seconds=0.2)
    with serving(jay_side, [wait]):
        assert jay_side.ended(call)["outcome"] == ("timed_out" if late else "done")
    first, second = jay_side.times["end"]
    assert second - first >= 0.95  # as `Retry-After` said


def test_the_rows_wait_as_long_as_jay_says(jay_side: Serving) -> None:
    from jay_sdk import Rows

    @tool(effect="read", returns=())
    def count(orders: Rows) -> int:
        """Counts."""
        return len(orders)

    jay_side.instead["rows"] = [refusal(429, "rate_limited", after=2)]
    call = jay_side.queue("count", rows=["orders"])
    jay_side.sets[call] = {"orders": {"columns": [], "rows": []}}
    with serving(jay_side, [count]):
        assert jay_side.ended(call)["result"] == 0
    first, second = jay_side.times["rows"]
    assert second - first >= 1.95


@pytest.mark.parametrize(
    "reply, least, most",
    [
        (Reply(silent=True), 0.0, 0.8),  # the next is counted from the start of this one
        (refusal(429, "rate_limited", after=30), 0.95, 1.4),  # cut: Jay allows 10 s of silence
    ],
    ids=["hangs", "asked_to_wait"],
)
def test_the_signs_of_life_keep_their_time(
    jay_side: Serving,
    release: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    reply: Reply,
    least: float,
    most: float,
) -> None:
    assert _serve.KEEP_WAIT <= 3
    monkeypatch.setattr(_serve, "KEEP_EVERY", 0.5)
    monkeypatch.setattr(_serve, "KEEP_WAIT", 0.5)

    @tool(effect="read", returns=())
    def wait() -> None:
        """Waits."""
        release.wait(20)

    call = jay_side.queue("wait")
    jay_side.instead["keep"] = [reply]
    with serving(jay_side, [wait]):
        until(lambda: len(jay_side.times.get("keep", [])) > 1)
        release.set()
        jay_side.ended(call)
    first, second = jay_side.times["keep"][:2]
    assert least <= second - first <= most


def test_a_token_that_is_being_renewed_holds_nobody_back_while_the_old_one_is_good(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch, release: threading.Event
) -> None:
    session = _session.of(Jay())
    old = session.token()
    made = _access.token

    def slow(*args: object) -> str:
        release.wait(20)
        return made(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(_access, "token", slow)
    session._born -= 550
    started = time.monotonic()
    assert session.token(aside=True) == old and time.monotonic() - started < 1
    release.set()
    until(lambda: session.token(aside=True) != old)
    session._born -= 700  # dead: waited for
    newer = session._token
    assert session.token() != newer
