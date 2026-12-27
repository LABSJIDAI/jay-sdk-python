"""`Jay.serve`: what it takes, what it runs, and what goes back."""

import asyncio
import logging
import random
import threading
from collections.abc import Iterator

import pytest
from cli import until
from server import Reply, Stub
from serving import Serving, serving

from jay_sdk import (
    Jay,
    JayError,
    ToolContext,
    ToolError,
    _serve,
    tool,
)


@pytest.fixture
def release() -> Iterator[threading.Event]:
    """Lets the functions that wait for it end; set at the test's end whatever happens."""
    event = threading.Event()
    yield event
    event.set()


@tool(effect="read", returns=())
def line_status(line: str) -> str:
    """Current state of a production line."""
    return f"line {line} runs"


@tool(effect="read", returns=())
def faulty(how: str) -> int:
    """Goes wrong as it is told to."""
    if how == "words":
        raise ToolError("No such line; the lines are L1 to L6")
    if how == "shape":
        return "SECRET-RESULT"  # type: ignore[return-value]
    raise KeyError(f"SECRET-ERROR {how}")


def test_it_declares_then_works_and_says_which_tools_wait_for_approval(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    jay_side.states = {"faulty": "draft"}
    call = jay_side.queue("line_status", {"line": "3"})
    with serving(jay_side, [line_status, faulty]):
        assert jay_side.ended(call) == {"outcome": "done", "result": "line 3 runs"}
    assert jay_side.declared == [[line_status.definition(), faulty.definition()]]
    [waits] = [r.getMessage() for r in caplog.records if "approv" in r.getMessage()]
    assert "faulty" in waits and "line_status" not in waits
    assert len(jay_side.left) == 1  # it gave its place back


def test_a_function_is_told_of_its_call(jay_side: Serving) -> None:
    @tool(effect="read", returns=())
    def who(context: ToolContext) -> list[str | None]:
        """Who asks."""
        return [context.call_id, context.run_id, context.environment, context.person]

    call = jay_side.queue("who")
    with serving(jay_side, [who]):
        assert jay_side.ended(call)["result"] == [call, "run-1", "test", "p-1"]


def test_a_call_with_an_unknown_kind_or_a_digest_it_did_not_declare_is_never_run(
    jay_side: Serving,
) -> None:
    ran: list[str] = []

    @tool(effect="read", returns=())
    def mark() -> None:
        """Marks that it ran."""
        ran.append("x")

    calls = [
        jay_side.queue("mark", kind="write"),
        jay_side.queue("mark", digest="f" * 64),
        jay_side.queue("other", digest="f" * 64),
    ]
    with serving(jay_side, [mark]):
        for call in calls:
            assert jay_side.ended(call) == {"outcome": "not_run"}
    assert ran == []


def test_an_error_of_the_function_stays_here_and_only_tool_errors_words_go(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    words = jay_side.queue("faulty", {"how": "words"})
    other = jay_side.queue("faulty", {"how": "SECRET-ARGUMENT"})
    shape = jay_side.queue("faulty", {"how": "shape"})
    wrong = jay_side.queue("faulty", {"how": 7})
    with serving(jay_side, [faulty]):
        assert jay_side.ended(words) == {
            "outcome": "failed",
            "error": "No such line; the lines are L1 to L6",
        }
        assert jay_side.ended(other) == {"outcome": "failed"}
        assert jay_side.ended(shape) == {"outcome": "failed"}
        refused = jay_side.ended(wrong)
    assert refused["outcome"] == "arguments_refused" and refused["error"].startswith("how:")
    said = caplog.text
    assert "KeyError" in said and "test_serve.py" in said  # where it went wrong
    assert "not what the tool declared" in said
    assert "SECRET" not in said


def test_the_log_names_the_call_the_tool_and_the_time_and_no_value(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    call = jay_side.queue("line_status", {"line": "SECRET-LINE"})
    with serving(jay_side, [line_status]):
        jay_side.ended(call)
    [line] = [r.getMessage() for r in caplog.records if call in r.getMessage()]
    assert "line_status" in line and "done" in line and " s" in line
    assert "SECRET" not in caplog.text and "p-1" not in caplog.text


def test_four_at_once_and_a_fifth_is_not_taken(jay_side: Serving, release: threading.Event) -> None:
    running: list[str] = []

    @tool(effect="read", returns=(), at_once=4)
    def wait(n: str) -> str:
        """Waits."""
        running.append(n)
        release.wait(20)
        return n

    calls = [jay_side.queue("wait", {"n": str(n)}) for n in range(5)]
    with serving(jay_side, [wait]):
        until(lambda: len(running) == 4)
        kept = len(jay_side.kept)
        until(lambda: len(jay_side.kept) > kept + 2)  # time enough for a fifth
        assert len(running) == 4 and len(jay_side.queued) == 1
        assert sorted(jay_side.kept[-1]) == sorted(calls[:4])
        release.set()
        for n, call in enumerate(calls):
            assert jay_side.ended(call)["result"] == str(n)
    claims = jay_side.stub.of("POST /sdk/v1/calls/claim")
    assert claims[0].body == {"free": 4}


@tool(effect="read", returns=())
def quick() -> str:
    """Answers at once."""
    return "ok"


def test_a_function_that_never_returns_ends_at_its_time_and_the_others_go_on(
    jay_side: Serving, release: threading.Event
) -> None:
    @tool(effect="read", returns=())
    def stuck() -> None:
        """Never returns."""
        release.wait(20)

    hung = jay_side.queue("stuck", seconds=0.2)
    with serving(jay_side, [stuck, quick]):
        assert jay_side.ended(hung) == {"outcome": "timed_out"}
        other = jay_side.queue("quick")
        assert jay_side.ended(other)["result"] == "ok"
        assert jay_side.stub.of("POST /sdk/v1/calls/claim")[-1].body == {"free": 3}
        release.set()
    assert len(jay_side.of_call(hung)) == 1  # what it gave late is not sent


def test_when_every_place_hangs_it_leaves_with_an_error_for_the_service_manager(
    jay_side: Serving, release: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_serve, "HUNG_AFTER", 0.2)

    @tool(effect="read", returns=(), at_once=4)
    def stuck() -> None:
        """Never returns."""
        release.wait(20)

    calls = [jay_side.queue("stuck", seconds=0.1) for _ in range(4)]
    with pytest.raises(JayError) as caught, serving(jay_side, [stuck]) as (_, _thread, raised):
        until(lambda: raised)
    assert caught.value.code == "hung"
    assert [jay_side.ended(call)["outcome"] for call in calls] == ["timed_out"] * 4
    assert len(jay_side.left) == 1


def test_an_async_function_runs_and_is_cut_at_its_time(jay_side: Serving) -> None:
    cut: list[int] = []

    @tool(effect="read", returns=(), at_once=4)
    async def nap(seconds: float) -> str:
        """Sleeps."""
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            cut.append(1)
            raise
        return "woke"

    fine = jay_side.queue("nap", {"seconds": 0})
    # time enough to begin on a slow machine: what has not begun by its end is not begun at all
    long = [jay_side.queue("nap", {"seconds": 30}, seconds=2) for _ in range(4)]
    with serving(jay_side, [nap]):
        assert jay_side.ended(fine)["result"] == "woke"
        for call in long:
            assert jay_side.ended(call) == {"outcome": "timed_out"}
        until(lambda: len(cut) == 4)
        after = jay_side.queue("nap", {"seconds": 0})
        assert jay_side.ended(after)["result"] == "woke"  # their places are free


def test_no_sign_of_life_for_a_call_whose_answer_was_lost(jay_side: Serving) -> None:
    ran: list[int] = []

    @tool(effect="read", returns=())
    def mark() -> None:
        """Marks that it ran."""
        ran.append(1)

    with serving(jay_side, [mark]):
        until(lambda: jay_side.stub.of("POST /sdk/v1/calls/claim"))
        jay_side.lose = {"claim"}
        until(lambda: not jay_side.lose)
        jay_side.lose = {"claim"}  # the next answer that holds the call is lost
        call = jay_side.queue("mark")
        until(lambda: jay_side.given and not jay_side.lose)
        jay_side.lose = set()
        assert all(call not in named for named in jay_side.kept) and ran == []
        jay_side.queue("mark", call_id=call)  # Jay gives it again
        jay_side.ended(call)
    assert ran == [1]


def test_a_call_jay_lets_go_of_sends_nothing(jay_side: Serving, release: threading.Event) -> None:
    @tool(effect="read", returns=(), at_once=2)
    def wait(n: str) -> None:
        """Waits."""
        release.wait(20)

    gone, stays = jay_side.queue("wait", {"n": "1"}), jay_side.queue("wait", {"n": "2"})
    with serving(jay_side, [wait]):
        until(lambda: jay_side.kept and sorted(jay_side.kept[-1]) == sorted([gone, stays]))
        jay_side.stops = {gone}  # another machine's by now, after a sleep
        until(lambda: jay_side.kept[-1] == [stays])
        release.set()
        jay_side.ended(stays)
    assert jay_side.of_call(gone) == []


def test_an_end_jay_does_not_take_is_not_sent_again(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    jay_side.taken = False
    call = jay_side.queue("quick")
    with serving(jay_side, [quick]):
        until(lambda: "not taken" in caplog.text)
    assert len(jay_side.of_call(call)) == 1


def test_jay_away_for_five_minutes_and_back(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch, release: threading.Event
) -> None:
    spreads: list[tuple[float, float]] = []

    def uniform(low: float, high: float) -> float:
        spreads.append((low, high))
        return 0.02

    monkeypatch.setattr(random, "uniform", uniform)

    @tool(effect="read", returns=())
    def wait() -> str:
        """Waits."""
        release.wait(20)
        return "kept"

    held = jay_side.queue("wait")
    with serving(jay_side, [wait, quick]) as (_, thread, _raised):
        until(lambda: jay_side.given)
        jay_side.down = True
        release.set()  # its end waits for Jay
        until(lambda: len(spreads) > 5)
        assert thread.is_alive()
        jay_side.down = False
        assert jay_side.ended(held)["result"] == "kept"
        until(lambda: len(jay_side.declared) == 2)  # declared again
        after = jay_side.queue("quick")
        assert jay_side.ended(after)["result"] == "ok"
    assert set(spreads) == {(0, 10.0)}


def test_a_place_another_copy_still_holds_is_waited_for(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_serve, "MOST_WAIT", 0.05)
    [machine] = jay_side.open_machines()
    jay_side.running.add(machine["id"])
    call = jay_side.queue("quick")
    with serving(jay_side, [quick]):
        until(lambda: len(jay_side.stub.of("POST /sdk/v1/token")) > 1)
        jay_side.running.clear()
        assert jay_side.ended(call)["result"] == "ok"


@pytest.mark.parametrize(
    ("status", "body", "kind", "said"),
    [
        (422, {"code": "shape_refused", "field": "tools.0.input_schema"}, JayError,
         "tools.0.input_schema"),
        (403, {"code": "action_refused"}, JayError, "paired for the other"),
    ],
)  # fmt: skip
def test_what_only_a_person_can_mend_ends_it(
    jay_side: Serving, status: int, body: dict[str, str], kind: type[JayError], said: str
) -> None:
    jay_side.instead["tools"] = [Reply(status, {"message": "no", **body})]
    with pytest.raises(kind, match=said), serving(jay_side, [quick]) as (_, _thread, raised):
        until(lambda: raised)


def test_serve_inside_a_running_loop_says_what_to_do(jay_side: Serving) -> None:
    async def main() -> None:
        Jay().serve(tools=[quick])

    with pytest.raises(RuntimeError, match=r"asyncio\.to_thread"):
        asyncio.run(main())
    assert jay_side.stub.calls == []


def test_what_it_is_given_must_be_tools_of_their_own_names(jay_side: Serving) -> None:
    def plain() -> None:
        """Is no tool."""

    for tools in ([], [plain], [quick, quick]):
        with pytest.raises((TypeError, ValueError)):
            Jay().serve(tools=tools)  # type: ignore[arg-type]


def test_with_no_pairing_serving_says_to_pair(stub: Stub) -> None:
    with pytest.raises(JayError, match="not paired"):
        Jay(base_url=stub.url).serve(tools=[quick])
