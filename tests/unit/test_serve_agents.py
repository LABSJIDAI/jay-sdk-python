"""`Jay.serve(agents=[...])`: the two declarations, an agent's functions and its checks."""

import asyncio
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from cli import until
from server import Reply
from serving import Serving, serving

from jay_sdk import Agent, AsyncJay, Jay, TryAgain, Worked, _serve, tool
from jay_sdk._declare import Declared, declare
from jay_sdk._errors import Refused
from jay_sdk.testing import FakeJay


@dataclass
class Plan:
    line: str
    total: Worked[Decimal]


@pytest.fixture
def release() -> Iterator[threading.Event]:
    event = threading.Event()
    yield event
    event.set()


@tool(effect="read", returns=())
def line_status(line: str) -> str:
    """Current state of a production line."""
    return f"line {line} runs"


@tool(effect="read", returns=())
def capacity(line: str) -> int:
    """Hours of a line."""
    return 8


def _agent(slug: str = "planner", tools: tuple[object, ...] = (capacity,)) -> Agent[Plan]:
    return Agent(
        slug,
        description="Plans.",
        instructions="SECRET-ORDER",
        tools=tools,  # type: ignore[arg-type]
        output=Plan,
    )


def _checked(seen: list[Plan], release: threading.Event | None = None) -> Agent[Plan]:
    planner = _agent()

    @planner.check
    def holds(plan: Plan) -> None:
        """Holds what it must."""
        seen.append(plan)
        if plan.line == "again":
            raise TryAgain("Move one of them")
        if plan.line == "long":
            raise TryAgain("x" * 600)
        if plan.line == "no":
            return False  # type: ignore[return-value]
        if plan.line == "broken":
            raise KeyError("SECRET-ERROR")
        if plan.line == "slow" and release:
            release.wait(20)

    return planner


OUTPUT = {"line": "L1", "total": "12.50"}


def test_it_declares_tools_then_agents_and_offers_to_the_chat_only_what_is_in_tools(
    jay_side: Serving,
) -> None:
    both = _agent("both", (capacity, line_status))
    one = _agent("one")
    with serving(jay_side, [line_status], agents=[both, one]):
        until(lambda: jay_side.declared_agents)
    assert jay_side.put == ["tools", "agents"]
    assert jay_side.declared == [[line_status.definition()]]
    assert jay_side.declared_agents == [[both.definition(), one.definition()]]


def test_agents_are_enough_and_their_functions_run_at_jays_call(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ran: list[str] = []

    @tool(effect="read", returns=())
    def mark(line: str) -> str:
        """Marks."""
        ran.append(line)
        return line

    agents = [_agent("one", (mark,)), _agent("two", (mark,))]
    jay_side.states = {"two": "draft"}
    with serving(jay_side, [], agents=agents):
        until(lambda: jay_side.declared_agents)
        call = jay_side.queue("mark", {"line": "3"})
        assert jay_side.ended(call) == {"outcome": "done", "result": "3"}
    assert ran == ["3"]
    assert jay_side.declared == [[]]
    [waits] = [r.getMessage() for r in caplog.records if "approv" in r.getMessage()]
    assert "two" in waits and "one" not in waits
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize(
    "line, environment, end",
    [
        ("L1", "test", {"outcome": "done"}),
        ("again", "test", {"outcome": "failed", "error": "Move one of them"}),
        ("long", "live", {"outcome": "failed", "error": "x" * 500}),
        ("long", "test", {"outcome": "failed"}),
        ("no", "test", {"outcome": "failed"}),
        ("broken", "test", {"outcome": "failed"}),
    ],
)
def test_how_a_check_ends(
    jay_side: Serving,
    caplog: pytest.LogCaptureFixture,
    line: str,
    environment: str,
    end: dict[str, str],
) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[Plan] = []
    with serving(jay_side, [], agents=[_checked(seen)]):
        call = jay_side.queue_check(
            "planner", "holds", {**OUTPUT, "line": line}, environment=environment
        )
        assert jay_side.ended(call) == end
    assert seen == [Plan(line, Decimal("12.50"))]  # the value became the class
    assert "SECRET" not in caplog.text and "Move one" not in caplog.text
    assert "12.50" not in caplog.text
    if line == "broken":
        assert "KeyError at " in caplog.text


def test_a_result_that_does_not_fit_the_class_never_reaches_the_check(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[Plan] = []
    with serving(jay_side, [], agents=[_checked(seen)]):
        call = jay_side.queue_check("planner", "holds", {"line": "L1", "total": "SECRET"})
        assert jay_side.ended(call) == {"outcome": "failed"}
    assert not seen and "SECRET" not in caplog.text


def test_a_slow_check_times_out_and_one_runs_beside_a_function(
    jay_side: Serving, release: threading.Event
) -> None:
    seen: list[Plan] = []
    with serving(jay_side, [], agents=[_checked(seen, release)]):
        slow = jay_side.queue_check("planner", "holds", {**OUTPUT, "line": "slow"}, seconds=2)
        until(lambda: seen)
        call = jay_side.queue("capacity", {"line": "L1"})
        assert jay_side.ended(call) == {"outcome": "done", "result": 8}
        assert jay_side.ended(slow) == {"outcome": "timed_out"}
        release.set()


def test_a_check_it_did_not_declare_is_not_run(jay_side: Serving) -> None:
    seen: list[Plan] = []
    with serving(jay_side, [], agents=[_checked(seen)]):
        until(lambda: "planner" in jay_side.agent_digests)
        calls = [
            jay_side.queue("holds", {"output": OUTPUT}, kind="check", digest="0" * 64),
            jay_side.queue_check("planner", "other", OUTPUT),
            jay_side.queue("holds", {"output": OUTPUT}, kind="hook"),
        ]
        for call in calls:
            assert jay_side.ended(call) == {"outcome": "not_run"}
    assert not seen


@pytest.mark.parametrize(
    "tools, agents, error",
    [
        ([], [], TypeError),
        ([], ["planner"], TypeError),
        ([], [_agent(), _agent()], ValueError),
        ([capacity], [_agent("p", (capacity.around(lambda f: f),))], ValueError),
    ],
    ids=["nothing", "no agent", "one slug twice", "two functions of one name"],
)
def test_what_serve_does_not_take(
    jay_side: Serving, tools: list[object], agents: list[object], error: type[Exception]
) -> None:
    with pytest.raises(error):
        Jay().serve(tools=tools, agents=agents)  # type: ignore[arg-type]


def test_without_agents_the_empty_list_is_said(jay_side: Serving) -> None:
    with serving(jay_side, [line_status]):
        until(lambda: jay_side.declared_agents)
    assert jay_side.put == ["tools", "agents"]
    assert jay_side.declared_agents == [[]]


def test_a_check_that_returns_something_says_what_to_do(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    with serving(jay_side, [], agents=[_checked([])]):
        call = jay_side.queue_check("planner", "holds", {**OUTPUT, "line": "no"})
        assert jay_side.ended(call) == {"outcome": "failed"}
    assert "check holds of agent planner: a check returns nothing: raise TryAgain" in caplog.text


@dataclass
class Shares:
    by_customer: dict[str, Decimal]


def test_a_result_that_does_not_fit_is_said_by_its_paths_alone(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    planner = Agent("planner", description="Plans.", instructions="Plan.", output=Shares)

    @planner.check
    def holds(plan: Shares) -> None:
        """Holds."""

    with serving(jay_side, [], agents=[planner]):
        for output in ({"by_customer": {"SECRET-NAME": "SECRET"}}, {"SECRET-FIELD": 1}):
            call = jay_side.queue_check("planner", "holds", output)
            assert jay_side.ended(call) == {"outcome": "failed"}
    said = "check holds of agent planner: the result does not fit its class: "
    assert said + "by_customer.*: " in caplog.text
    assert said + "*: there is no such field" in caplog.text
    assert "SECRET" not in caplog.text


def test_async_and_fake_take_agents_too(jay_side: Serving) -> None:
    FakeJay().serve(agents=[_agent()])
    with pytest.raises(ValueError):
        FakeJay().serve(agents=[_agent(), _agent()])

    async def go() -> None:
        jay = AsyncJay()
        task = asyncio.create_task(jay.serve(agents=[_agent()]))
        await asyncio.to_thread(until, lambda: jay_side.declared_agents)
        jay.stop()
        await task

    asyncio.run(go())


def test_a_jay_that_has_no_agents_yet_still_takes_the_tools(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def put(path: str, body: dict[str, Any]) -> dict[str, Any]:
        if path == "/sdk/v1/agents":
            raise Refused("Jay refused: not_found", "not_found", status=404)
        return {"tools": [{"name": "capacity", "digest": "d", "state": "approved"}]}

    said = declare(put, [capacity], [], Declared())
    assert said.functions == {"capacity": {"d"}}
    declare(put, [capacity], [], said)  # Jay restarted: said once, no more
    assert [r.getMessage() for r in caplog.records].count("jay: this Jay has no agents yet") == 1
    with pytest.raises(Refused):
        declare(put, [capacity], [_agent()], Declared())


def test_a_checks_call_of_over_a_megabyte_is_taken(jay_side: Serving) -> None:
    seen: list[Plan] = []
    with serving(jay_side, [], agents=[_checked(seen)]):
        call = jay_side.queue_check("planner", "holds", {**OUTPUT, "line": "x" * 1_200_000})
        assert jay_side.ended(call) == {"outcome": "done"}
    assert len(seen[0].line) == 1_200_000


def test_two_large_checks_and_a_call_come_in_one_claim_and_all_run(jay_side: Serving) -> None:
    seen: list[Plan] = []
    large = {**OUTPUT, "line": "x" * 1_200_000}
    with serving(jay_side, [], agents=[_checked(seen)]):
        until(lambda: "planner" in jay_side.agent_digests)
        with jay_side.lock:  # all three wait when the next claim looks
            checks = [jay_side.queue_check("planner", "holds", large) for _ in range(2)]
            call = jay_side.queue("capacity", {"line": "L1"})
        assert [jay_side.ended(one) for one in checks] == [{"outcome": "done"}] * 2
        assert jay_side.ended(call) == {"outcome": "done", "result": 8}
    assert [len(one.line) for one in seen] == [1_200_000] * 2


def test_a_claim_over_the_limit_is_not_read(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(_serve, "SPREAD", 0.05)
    seen: list[Plan] = []
    with serving(jay_side, [], agents=[_checked(seen)]):
        jay_side.queue_check("planner", "holds", {**OUTPUT, "line": "x" * 8_500_000})
        until(lambda: "asking again" in caplog.text)
        call = jay_side.queue("capacity", {"line": "L1"})
        assert jay_side.ended(call) == {"outcome": "done", "result": 8}
    assert not seen


def test_a_call_of_an_agent_says_whose_it_is(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    with serving(jay_side, [], agents=[_agent()]):
        until(lambda: "planner" in jay_side.agent_digests)
        call = jay_side.queue("capacity", {"line": "L1"}, agent="planner")
        other = jay_side.queue("capacity", {"line": "L1"}, agent="SECRET name")
        jay_side.ended(call)
        jay_side.ended(other)
    said = [r.getMessage() for r in caplog.records if call in r.getMessage()]
    assert "capacity of agent planner" in said[0]
    assert "SECRET" not in caplog.text


def test_a_declaration_that_did_not_arrive_in_time_is_sent_again(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(_serve, "SPREAD", 0.05)
    late = Reply(408, {"code": "body_too_slow", "message": "no"}, {"Connection": "close"})
    jay_side.instead["agents"] = [late, late]
    with serving(jay_side, [], agents=[_agent()]):
        until(lambda: "planner" in jay_side.agent_digests)
    said = [r.getMessage() for r in caplog.records if "asking again" in r.getMessage()]
    assert len(said) == 1 and "did not arrive" in said[0]
