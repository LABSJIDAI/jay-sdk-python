"""What Jay does not know is said, and a call is told by its name."""

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cli import until
from server import Reply
from tasks import Tasking, event

from jay_sdk import Agent, Jay, Limits, Refused, Rows, Work, tool
from jay_sdk.abilities import ask_person, data
from jay_sdk.testing import FakeJay, asks, calls, gives, reads, replies

CONTRACT = Path(__file__).parents[2] / "contract"
START = "POST /sdk/v1/agent-runs"


def _contract(name: str) -> Any:
    return json.loads((CONTRACT / f"{name}.json").read_text("utf-8"))


@dataclass
class Plan:
    total: Decimal


@tool(effect="read", returns=())
def capacity(orders: Rows, line: str) -> Plan:
    """Hours."""
    return Plan(Decimal("8"))


def _planner() -> Agent[Plan]:
    planner = Agent(
        "planner",
        description="Plans.",
        instructions="Plan.",
        tools=[capacity, data, ask_person("role:maintenance-lead")],
        ask_first=[capacity],
        output=Plan,
        limits=Limits(steps=60, hours=2, usd=3),
    )

    @planner.check
    def holds(plan: Plan, work: Work) -> None:
        """It holds."""

    return planner


def _fields(definitions: list[Any]) -> dict[str, set[str]]:
    """The fields at each level of these, a developer's own JSON Schema apart."""
    found: dict[str, set[str]] = {}

    def look(where: str, value: Any) -> None:
        if isinstance(value, list):
            for one in value:
                look(where, one)
        elif isinstance(value, dict):
            found.setdefault(where, set()).update(value)
            for name, inner in value.items():
                if not name.endswith("_schema"):
                    look(f"{where}.{name}", inner)

    look("", definitions)
    return found


def _beyond(sent: list[Any], theirs: list[Any]) -> dict[str, set[str]]:
    known = _fields(theirs)
    return {
        at: names - known.get(at, set())
        for at, names in _fields(sent).items()
        if names - known.get(at, set())
    }


def test_what_is_sent_holds_the_contracts_fields_alone(laptop_door: Tasking) -> None:
    door = laptop_door
    with Jay().agents.run(_planner(), "Plan"):
        until(lambda: door.declared_agents)
    [agent] = door.declared_agents[-1]
    [begun] = door.stub.of(START)
    assert agent["functions"] and agent["checks"] and agent["limits"] and agent["ask_first"]
    agents = [one["definition"] for one in _contract("agents")["good"]]
    tools = [one["definition"] for one in _contract("tools")["good"]]
    assert _beyond([agent], agents) == {}
    assert _beyond(agent["functions"], tools) == {}
    routes = _contract("calls")["routes"]
    [put] = door.stub.of("PUT /sdk/v1/tools")  # the body as it went
    assert set(put.body) <= set(routes["PUT /sdk/v1/tools"]["body"]["properties"])
    assert _beyond(put.body["tools"], tools) == {}
    body = _contract("agent_runs")["routes"]["POST /sdk/v1/agent-runs"]["body"]
    assert set(begun.body) <= set(body["properties"])


UNKNOWN = [
    pytest.param(one["field"], id=f"{name}: {one['case']}")
    for name in ("tools", "agents")
    for one in _contract(name)["refused"]
    if "does not know" in one["case"] and one["code"] == "shape_refused"
]


@pytest.mark.parametrize("field", UNKNOWN)
def test_a_field_jay_does_not_know_says_that_jay_is_older(laptop_door: Tasking, field: str) -> None:
    body = {"code": "shape_refused", "message": "no", "field": field}
    laptop_door.instead["agents"] = [Reply(422, body)]
    with pytest.raises(Refused) as caught:
        Jay().agents.run(_planner(), "Plan")
    said = str(caught.value)
    assert "Jay may be older than this jay-sdk" in said and f"({field})" in said
    assert "have Jay updated" in said and "\n" not in said


def test_a_shape_jay_does_not_take_is_not_called_a_new_field(laptop_door: Tasking) -> None:
    body = {"code": "shape_refused", "message": "no", "field": "planner.output_schema"}
    laptop_door.instead["agents"] = [Reply(422, body)]
    with pytest.raises(Refused, match="shape of a tool's values"):
        Jay().agents.run(_planner(), "Plan")


@pytest.mark.parametrize("name", ["queries", "result"])
def test_a_name_of_the_agents_loop_is_taken(name: str) -> None:
    def function() -> int:
        """Says."""
        return 1

    with pytest.raises(Exception, match="Jay's own"):
        tool(effect="read", returns=(), name=name)(function)


# What Jay answers of a task that reads, calls one function and asks: the contract's form.
RECORDED = [
    event(1, "begun"),
    event(2, "step_begun", step=1),
    event(3, "called", step=1, name="jay:data"),
    event(4, "step_ended", step=1),
    event(5, "step_begun", step=2),
    event(6, "waits", step=2),
    event(7, "answered", step=2),
    event(8, "called", step=2, name="capacity"),
    event(9, "step_ended", step=2),
    event(10, "step_begun", step=3),
    event(11, "called", step=3, name="jay:ask_person"),
    event(12, "waits", step=3),
    event(13, "step_ended", step=3),
    event(14, "answered", step=3),
    event(15, "step_begun", step=4),
    event(16, "step_ended", step=4),
    event(17, "ended", step=4),
]


def _happened(run: Any) -> list[tuple[int | None, str, str | None]]:
    """A program's own reading of what ran, in its order."""
    return [(one.step, one.kind, one.name) for one in run.events()]


def test_the_fake_and_jay_tell_the_same_steps_in_the_same_order(door: Tasking) -> None:
    door.log = RECORDED
    script = [
        reads([{"number": "A-1"}]),
        calls(capacity, line="L1", orders=[{"number": "A-1"}]),
        replies(True),
        asks("Which line?", why="Two lines are free"),
        replies("L1"),
        gives(Plan(Decimal("8"))),
    ]
    fake = FakeJay().script(script).agents.run(_planner(), "Plan")
    real = Jay().agents.run("planner", "Plan")
    assert _happened(fake)[1:] == _happened(real)[1:]


def test_a_step_begins_and_ends_once_whether_a_call_was_made_or_not() -> None:
    script = [
        calls(capacity, line="L1", orders=[]),
        replies(True),
        asks("Which line?", why="It decides the plan."),
        replies("L1"),
        calls(capacity, line="L2", orders=[]),
        replies(False),
        gives(Plan(Decimal("8"))),
    ]
    run = FakeJay().script(script).agents.run(_planner(), "Plan")
    assert [(one.step, one.kind, one.name) for one in run.events() if one.step] == [
        (1, "step_begun", None),
        (1, "waits", None),
        (1, "answered", None),
        (1, "called", "capacity"),
        (1, "step_ended", None),
        (2, "step_begun", None),
        (2, "called", "jay:ask_person"),
        (2, "waits", None),
        (2, "step_ended", None),
        (2, "answered", None),
        (3, "step_begun", None),
        (3, "waits", None),
        (3, "answered", None),
        (3, "step_ended", None),
        (4, "step_begun", None),
        (4, "step_ended", None),
        (4, "ended", None),
    ]


def test_a_task_stopped_at_a_calls_yes_ends_no_step() -> None:  # as Jay writes it
    fake = FakeJay().script([calls(capacity, line="L1", orders=[]), gives(Plan(Decimal("8")))])
    run = fake.agents.run(_planner(), "Plan")
    run.stop()
    assert [one.kind for one in run.events()][-2:] == ["waits", "ended"]


@pytest.mark.parametrize("field", ["confirm", None])
def test_a_task_refused_for_a_field_says_which(door: Tasking, field: str | None) -> None:
    body = {"code": "invalid_request", "message": "no", **({"field": field} if field else {})}
    door.instead["agent-runs"] = [Reply(422, body)]
    with pytest.raises(Refused) as caught:
        Jay().agents.run("planner", "Plan")
    said = str(caught.value)
    assert ("Jay may be older than this jay-sdk" in said) is bool(field)
    assert ("(confirm)" in said) is bool(field)
