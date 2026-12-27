"""A trial shows what the agent was told, and plays what somebody new could not."""

import logging
import pydoc
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from jay_sdk import (
    Agent,
    Jay,
    JayError,
    Limits,
    NotMet,
    NotReady,
    Refused,
    Rows,
    RunFailed,
    ToolError,
    TryAgain,
    Worked,
    tool,
)
from jay_sdk.abilities import ask_person
from jay_sdk.testing import FakeJay, asks, calls, costs, gives, no_answer, replies

WROTE: list[str] = []


@tool(effect="read", returns=())
def book(line: str) -> int:
    """Books a line."""
    WROTE.append(line)
    return 1


@tool(effect="read", returns=())
def gone() -> int:
    """Its system is away."""
    raise ConnectionError("SECRET-HOST")


@tool(effect="read", returns=())
def asserts() -> int:
    """Holds what a test says."""
    raise AssertionError("the line was not booked")


@tool(effect="read", returns=())
def says_no() -> int:
    """Says no."""
    raise ToolError("No such line")


@dataclass
class Plan:
    total: Decimal


def _agent(**more: object) -> Agent[Plan]:
    agent = Agent(
        "planner",
        description="Plans.",
        instructions="Plan.",
        tools=[book, gone, asserts, says_no, ask_person("role:lead")],
        output=Plan,
        ask_first=[book],
        **more,  # type: ignore[arg-type]
    )

    @agent.check
    def not_nothing(plan: Plan) -> None:
        """Never nothing."""
        if not plan.total:
            raise TryAgain("Nothing is planned")

    return agent


GOOD = Plan(Decimal(8))


def _told(jay: FakeJay) -> list[tuple[str | None, str]]:
    run = jay.agents.run(_agent(), "Plan")
    return [(one.name, one.text) for one in run.transcript() if one.who == "jay"]


def test_a_result_sent_back_stands_in_the_transcript_as_jays_words() -> None:
    jay = FakeJay().script([gives(Plan(Decimal(0))), gives(Plan(1)), gives(GOOD)])  # type: ignore[arg-type]
    assert _told(jay) == [
        (None, "not_nothing: Nothing is planned"),
        (None, "total: a Decimal is wanted, 1 (int) came"),
    ]


def test_a_function_that_breaks_tells_the_agent_and_the_log_and_the_script_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jay = FakeJay().script([calls(gone), calls(says_no), gives(GOOD)])
    assert _told(jay) == [("gone", "the tool failed"), ("says_no", "No such line")]
    [said] = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert "gone" in said and "ConnectionError at " in said and "SECRET" not in said


def test_an_assert_inside_a_function_fails_the_test() -> None:
    with pytest.raises(AssertionError, match="was not booked"):
        _told(FakeJay().script([calls(asserts), gives(GOOD)]))


@pytest.mark.parametrize("result", [Plan(1), {"total": 1}])  # type: ignore[arg-type]
def test_what_does_not_fit_is_still_given_as_plain_data(result: object) -> None:
    run = FakeJay().script([gives(result)]).agents.run(_agent(), "Plan")
    with pytest.raises(NotMet) as caught:
        run.output  # noqa: B018
    assert run.unfinished_output == {"total": 1}
    [line] = caught.value.lines
    assert line.field == "total" and "1 (int) came" in line.says
    assert "total; .lines holds" in str(caught.value) and "came" not in str(caught.value)


@pytest.mark.parametrize("yes, ran", [(True, ["L1"]), (False, [])])
def test_a_yes_or_no_before_a_call_is_true_or_false(yes: bool, ran: list[str]) -> None:
    WROTE.clear()
    jay = FakeJay().script([calls(book, line="L1"), replies(yes), gives(GOOD)])
    assert jay.agents.run(_agent(), "Plan").output == GOOD and ran == WROTE
    WROTE.clear()
    run = FakeJay().script([calls(book, line="L1"), gives(GOOD)]).agents.run(_agent(), "Plan")
    asked = run.question
    assert asked is not None
    assert run.answer(asked, yes) is True and ran == WROTE
    assert run.answer(asked, yes) is True and run.answer(asked, not yes) is False
    with pytest.raises(Refused, match="still waits"):  # by its id there is no question any more
        run.answer(asked.id, yes)


def test_true_is_no_answer_to_a_question_of_words() -> None:
    run = (
        FakeJay()
        .script([asks("Which?", why="It decides the plan."), gives(GOOD)])
        .agents.run(_agent(), "Plan")
    )
    assert run.question is not None
    with pytest.raises(Refused, match="True"):
        run.answer(run.question, True)
    with pytest.raises(AssertionError, match="True or False"):
        FakeJay().script(
            [asks("Which?", why="It decides the plan."), replies(True), gives(GOOD)]
        ).agents.run(_agent(), "Plan")


@pytest.mark.parametrize(
    "before", [asks("Which?", why="It decides the plan."), calls(book, line="L1")]
)
def test_nobody_answers_and_the_task_ends_as_jay_ends_it(before: object) -> None:
    WROTE.clear()
    run = FakeJay().script([before, no_answer()]).agents.run(_agent(), "Plan")  # type: ignore[list-item]
    assert (run.state, run.reason, WROTE) == ("failed", "no_answer", [])
    with pytest.raises(RunFailed, match="no_answer"):
        run.output  # noqa: B018
    with pytest.raises(AssertionError, match="asked nothing"):
        FakeJay().script([no_answer()]).agents.run(_agent(), "Plan")


def test_money_adds_up_and_at_the_limit_the_task_waits_for_it() -> None:
    steps = [costs("0.75"), calls(says_no), costs(Decimal("0.50"))]
    run = FakeJay().script(steps).agents.run(_agent(limits=Limits(usd=1)), "Plan")
    assert (run.cost_usd, run.state, run.waits_for) == (Decimal("1.25"), "waiting", "money")
    assert run.wait_until is not None and run.question is None
    with pytest.raises(NotReady, match="money"):
        run.wait(timeout=1)
    with pytest.raises(AssertionError, match="money"):
        run.output  # noqa: B018
    with pytest.raises(AssertionError, match="money"):
        FakeJay().script([costs(1), gives(GOOD)]).agents.run(_agent(limits=Limits(usd=1)), "P")
    short = FakeJay().script([costs(1), gives(GOOD)]).agents.run(_agent(), "P")
    assert short.cost_usd == 1 and short.state == "done"
    with pytest.raises(ValueError, match="float"):
        costs(0.5)  # type: ignore[arg-type]


def test_a_run_over_its_steps_says_the_limit() -> None:
    steps = [calls(says_no), gives(GOOD)]
    run = FakeJay().script(steps).agents.run(_agent(limits=Limits(steps=1)), "Plan")
    with pytest.raises(RunFailed, match=r"limit of 1 steps.*Limits\(steps="):
        run.output  # noqa: B018


def test_an_unpaired_machine_is_told_to_pair_and_of_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for address in ("", "https://jay.invalid"):
        monkeypatch.setenv("JAY_BASE_URL", address)
        with pytest.raises((ValueError, JayError)) as caught:
            Jay().agents.run("planner", "Plan")
        said = str(caught.value)
        assert "jay login" in said and "jay machine enroll" in said and "report key" not in said
    with pytest.raises((Refused, JayError), match="not paired"):
        Jay().serve(agents=[_agent()])
    with pytest.raises(ValueError, match="JAY_REPORT_KEY"), Jay().track("finance__night"):
        pass


@dataclass
class Row:
    name: str


@dataclass
class Nested:
    one: Row
    many: dict[str, int]


@pytest.mark.parametrize(
    "result, path, came",
    [
        ({"one": 5, "many": {}}, "one", "5 (int) came"),
        ({"one": {"name": "a"}, "many": [1]}, "many", "[1] (list) came"),
        (Nested("x", {}), "one", "'x' (str) came"),  # type: ignore[arg-type]
        (Nested(Row("a"), 7), "many", "7 (int) came"),  # type: ignore[arg-type]
    ],
)
def test_an_object_that_is_wanted_says_what_came(result: object, path: str, came: str) -> None:
    agent = Agent("planner", description="P.", instructions="P.", output=Nested)
    run = FakeJay().script([gives(result)]).agents.run(agent, "Plan")
    with pytest.raises(NotMet) as caught:
        run.output  # noqa: B018
    [line] = caught.value.lines
    assert line.field == path and line.says.endswith(f"is wanted, {came}")


def test_a_questions_time_is_the_agents_wait_days() -> None:
    agent = _agent(limits=Limits(wait_days=2))
    run = (
        FakeJay()
        .script([asks("Which?", why="It decides the plan."), gives(GOOD)])
        .agents.run(agent, "Plan")
    )
    assert run.question is not None and run.wait_until == run.question.until
    left = run.question.until - datetime.now(timezone.utc)
    assert timedelta(days=1) < left <= timedelta(days=2)


def test_help_of_worked_says_our_words() -> None:
    said = pydoc.plain(pydoc.render_doc(Worked))
    assert "agent works out or" in said and "Add context-specific metadata" not in said


def test_the_question_before_a_call_reads_as_a_sentence() -> None:
    run = FakeJay().script([calls(book, line="L1")]).agents.run(_agent(), "Plan")
    assert run.question is not None and run.question.text == "Books a line.\nline: L1"


def test_a_decimal_too_long_says_how_long_it_may_be() -> None:
    said = _told(FakeJay().script([gives(Plan(Decimal("1e200"))), gives(GOOD)]))
    assert "100 places at most" in said[0][1]


def test_the_arguments_of_a_question_are_never_cut() -> None:
    line = "y" * 990
    run = FakeJay().script([calls(book, line=line)]).agents.run(_agent(), "Plan")
    assert run.question is not None
    assert run.question.text.endswith(f"line: {line}") and len(run.question.text) <= 1000


def test_arguments_too_long_to_ask_about_are_refused_and_nobody_is_asked() -> None:
    before = len(WROTE)
    jay = FakeJay().script([calls(book, line="y" * 995), gives(GOOD)])
    assert _told(jay) == [("book", "its arguments are over 1,000 characters: nobody is asked")]
    assert len(WROTE) == before


@tool(effect="read", returns=())
def stop_line(orders: Rows, line: str, hours: int = 8, note: str | None = None) -> int:
    """Stops a line."""
    return hours


def test_the_question_shows_every_value_the_function_will_get() -> None:
    agent = Agent(
        "stopper",
        description="Stops.",
        instructions="Stop.",
        tools=[stop_line],
        ask_first=[stop_line],
        output=Plan,
    )
    step = calls(stop_line, line="L1", orders=[{"no": 1}, {"no": 2}])
    run = FakeJay().script([step]).agents.run(agent, "Stop")
    assert run.question is not None
    assert run.question.text == "Stops a line.\norders: 2 rows\nline: L1\nhours: 8\nnote: null"
