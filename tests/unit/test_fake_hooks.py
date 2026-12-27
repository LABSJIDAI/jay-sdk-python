"""`FakeJay` runs an agent's hooks as `serve` does, and takes what the door takes."""

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, PrivateAttr
from test_agent_whole import Registers, registered

from jay_sdk import Agent, Refused, ToolError, TryAgain, Work, Worked, tool
from jay_sdk.testing import FakeJay, calls, gives


@dataclass
class Plan:
    total: Worked[Decimal]


ran: list[str] = []


@tool(effect="read", returns=())
def capacity(line: str, weeks: int = 2) -> int:
    """Hours of a line."""
    ran.append(line)
    if line == "broken":
        raise ToolError("No such line")
    return 8


class Locked(BaseModel):
    _lock: Any = PrivateAttr(default_factory=threading.Lock)


@tool(effect="read", returns=())
def held(one: Locked) -> int:
    """Holds."""
    ran.append("held")
    return 1


@pytest.fixture(autouse=True)
def _nothing_ran() -> None:
    ran.clear()


def _agent(**more: Any) -> Agent[Plan]:
    said: dict[str, Any] = {"tools": [capacity, held], **more}
    return Agent("planner", description="P.", instructions="P.", output=Plan, **said)


def _told(agent: Agent[Plan], *steps: Any) -> list[tuple[str, str]]:
    """Who said what, of each call of a run of `steps`."""
    run = FakeJay().script([*steps, gives(Plan(Decimal(1)))]).agents.run(agent, "Plan")
    run.wait()
    return [(turn.who, turn.text) for turn in run.transcript() if turn.name]


def test_the_hooks_run_around_a_scripted_call() -> None:
    planner = _agent()
    seen: list[Any] = []

    @planner.before_tool
    def look(name: str, arguments: Mapping[str, Any]) -> None:
        seen.append(("before", name, dict(arguments)))

    @planner.after_tool
    def after(name: str, arguments: Mapping[str, Any], result: object) -> None:
        seen.append(("after", name, result))

    @planner.on_error
    def told(name: str, arguments: Mapping[str, Any], error: BaseException) -> None:
        seen.append(("error", name, type(error)))

    said = _told(planner, calls(capacity, line="L1"), calls(capacity, line="broken"))
    assert said == [("function", "8"), ("jay", "No such line")]
    assert seen == [
        ("before", "capacity", {"line": "L1", "weeks": 2}),
        ("after", "capacity", 8),
        ("before", "capacity", {"line": "broken", "weeks": 2}),
        ("error", "capacity", ToolError),
    ]


@pytest.mark.parametrize(
    ("fault", "words"),
    [(ToolError("Not on a Friday"), "Not on a Friday"), (KeyError("SECRET"), "the tool failed")],
)
def test_a_refusal_holds_the_call_and_a_check_is_told(
    fault: Exception, words: str, caplog: pytest.LogCaptureFixture
) -> None:
    planner = _agent()
    made: list[bool] = []

    @planner.before_tool
    def look(name: str, arguments: Mapping[str, Any]) -> None:
        raise fault

    @planner.check
    def counted(plan: Plan, work: Work) -> None:
        """Counted."""
        made.extend(call.ok for call in work.calls)
        if not work.calls:
            raise TryAgain("none")

    assert _told(planner, calls(capacity, line="L1")) == [("jay", words)]
    assert ran == [] and made == [False]
    assert "SECRET" not in caplog.text


def test_what_cannot_be_copied_is_not_run_here_either(caplog: pytest.LogCaptureFixture) -> None:
    planner = _agent()
    planner.before_tool(lambda name, arguments: None)
    [(who, words)] = _told(planner, calls(held, one={}))
    assert who == "jay" and words.startswith("arguments: one: it cannot be copied")
    assert ran == []


def test_an_agent_without_hooks_runs_as_it_did() -> None:
    assert _told(_agent(), calls(held, one={})) == [("function", "1")]


def test_a_before_tool_that_holds_by_assert_holds_the_call_as_in_serve() -> None:
    planner = _agent()

    @planner.before_tool
    def look(name: str, arguments: Mapping[str, Any]) -> None:
        assert arguments["line"] == "north"

    assert _told(planner, calls(capacity, line="L1")) == [("jay", "the tool failed")]
    assert ran == []


def test_an_assert_of_the_function_itself_stays_the_tests_word() -> None:
    @tool(effect="read", returns=())
    def asserting() -> int:
        """Asserts."""
        raise AssertionError("the test's own")

    planner = _agent(tools=[asserting])
    planner.before_tool(lambda name, arguments: None)
    with pytest.raises(AssertionError, match="the test's own"):
        _told(planner, calls(asserting))


def test_a_scripted_call_has_one_set_of_hooks() -> None:
    planner = _agent(tools=[registered])
    planner.after_tool(lambda name, arguments, result: None)
    Registers.late.append(planner)
    said = _told(planner, calls(registered, one={}), calls(registered, one={}))
    assert said == [("function", "ok"), ("jay", "Held")]


def test_the_declaration_is_taken_up_to_8_mib() -> None:
    planner = _agent()
    size = [8 * 1048576 - len('{"agents":[{"x":""}]}')]
    planner.definition = lambda: {"x": "a" * size[0]}  # type: ignore[method-assign]
    FakeJay().serve(agents=[planner])
    size[0] += 1
    with pytest.raises(Refused, match="8 MB") as error:
        FakeJay().serve(agents=[planner])
    assert error.value.code == "payload_too_large"
