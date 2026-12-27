"""`FakeJay` where a program could learn something that is not so of Jay."""

from dataclasses import dataclass
from typing import Any

import pytest

from jay_sdk import Agent, JayError, Work, tool
from jay_sdk.abilities import ask_person
from jay_sdk.testing import (
    FakeJay,
    ScriptStep,
    asks,
    calls,
    gives,
    no_answer,
    replies,
)


def _order() -> Any:
    """A new function object each time, as a reload of its file gives."""

    @tool(effect="read", returns=())
    def order(number: str) -> str:
        """An order."""
        return f"order {number}"

    return order


@dataclass
class Short:
    total: int


@dataclass
class Long:
    total: int
    supplier: str


def _agent(function: Any, output: type = Short, seen: list[Work] | None = None) -> Agent[Any]:
    agent: Agent[Any] = Agent(
        "buyer",
        description="Buys.",
        instructions="Buy.",
        tools=[function, ask_person("role:lead")],
        ask_first=[function],
        output=output,
    )
    if seen is not None:

        @agent.check
        def look(result: Short, work: Work) -> None:
            """Looks."""
            seen.append(work)

    return agent


def _outcomes(run: Any) -> list[str]:
    return [one.outcome for one in run.events() if one.kind == "step_ended"]


def test_a_scripts_call_is_matched_by_the_functions_name() -> None:
    seen: list[Work] = []
    step: ScriptStep = calls(_order(), number="1")
    jay = FakeJay().script([step, replies(True), gives(Short(1))])
    run = jay.agents.run(_agent(_order(), seen=seen), "Buy")
    assert [(call.tool, call.result) for call in seen[0].calls] == [("order", "order 1")]
    assert run.state == "done"


def test_events_of_a_task_that_waits_say_what_to_do() -> None:
    jay = FakeJay().script([asks("Which?", why="Two fit.")])
    run = jay.agents.run(_agent(_order()), "Buy")
    with pytest.raises(AssertionError, match=r"run\.answer.*leave the loop at `waits`"):
        list(run.events())


def test_the_same_key_reads_the_old_result_with_the_new_class() -> None:
    order = _order()
    jay = FakeJay().script([gives(Short(1))])
    first = jay.agents.run(_agent(order), "Buy", key="k")
    again = jay.agents.run(_agent(order, Long), "Buy", key="k")
    assert again.id == first.id
    with pytest.raises(JayError) as no:
        _ = again.output
    assert (no.value.code, no.value.data) == ("result_does_not_fit", {"total": 1})  # type: ignore[attr-defined]
    assert first.output == Short(1)  # the object in hand keeps its class
    assert jay.agents.get(first.id).output == {"total": 1}  # by an id: plain data


def test_a_second_object_of_a_task_sees_it_go_on() -> None:
    order = _order()
    agent = _agent(order)
    jay = FakeJay().script([calls(order, number="1"), gives(Short(1))])
    first = jay.agents.run(agent, "Buy", key="k")
    other = jay.agents.get(first.id)
    assert other.question is not None and other.state == "waiting"
    assert other.answer(other.question, True)
    assert first.state == other.state == "done" and other.steps == first.steps == 2
    assert other.wait().output == {"total": 1}
    assert [one.n for one in other.events()] == [one.n for one in first.events()]
    assert other.transcript() == first.transcript()


@pytest.mark.parametrize("said", ["no", "too long to ask"])
def test_a_step_with_a_call_that_was_not_run(said: str) -> None:
    order = _order()
    call = [calls(order, number="1"), replies(False)]
    if said == "too long to ask":
        call = [calls(order, number="1" * 1100)]
    jay = FakeJay().script([*call, gives(Short(1))])
    run = jay.agents.run(_agent(order), "Buy")
    assert _outcomes(run) == ["calls_refused", "done"]


def test_a_result_that_is_not_taken_is_a_call_not_run() -> None:
    @dataclass
    class Share:
        by_line: dict[str, int]

    jay = FakeJay().script([gives(Share({"k" * 201: 1})), gives(Share({}))])
    run = jay.agents.run(_agent(_order(), Share), "Buy")
    assert _outcomes(run) == ["calls_refused", "done"]


@pytest.mark.parametrize("over", ["lapsed", "stopped"])
def test_a_call_that_nobody_said_yes_to_has_no_step_end(over: str) -> None:
    order = _order()
    end = [no_answer()] if over == "lapsed" else []
    jay = FakeJay().script([calls(order, number="1"), *end])
    run = jay.agents.run(_agent(order), "Buy")
    run.stop()
    kinds = [one.kind for one in run.events()]
    assert kinds == ["begun", "step_begun", "waits", "ended"]


def test_a_question_that_lapses_has_its_step_ended_before() -> None:
    jay = FakeJay().script([asks("Which?", why="Two fit."), no_answer()])
    run = jay.agents.run(_agent(_order()), "Buy")
    assert _outcomes(run) == ["done"]
