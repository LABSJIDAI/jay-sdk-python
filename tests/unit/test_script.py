"""`FakeJay.script`: a task played with no network; the developer's functions and checks run."""

import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest

import jay_sdk
from jay_sdk import (
    Agent,
    JayError,
    Limits,
    NotMet,
    NotReady,
    Refused,
    Rows,
    RunFailed,
    RunStopped,
    ToolError,
    TryAgain,
    Worked,
    _fake_agents,
    tool,
)
from jay_sdk._fake_agent import NO, YES
from jay_sdk._judged import ONLY_GIVEN
from jay_sdk.abilities import ask_person, data, queries
from jay_sdk.testing import FakeJay, asks, calls, gives, reads, replies

RAN: list[tuple[str, int]] = []


@tool(effect="read", returns=())
def capacity(orders: Rows, line: str) -> int:
    """Hours of a line."""
    RAN.append((line, len(orders)))
    return 8


@tool(effect="read", returns=())
def other() -> int:
    """Another."""
    return 1


@dataclass
class Plan:
    line: str
    total: Worked[Decimal]


def _planner(*tools: Any) -> Agent[Plan]:
    planner = Agent(
        "planner",
        description="Plans.",
        instructions="Plan.",
        tools=tools or (capacity, data, ask_person("role:lead")),
        output=Plan,
    )

    @planner.check
    def not_l9(plan: Plan) -> None:
        """Never L9."""
        if plan.line == "L9":
            raise TryAgain("SECRET-WORDS not that line")

    return planner


GOOD = Plan("L1", Decimal("8"))


def test_the_steps_are_played_and_the_functions_and_checks_really_run(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_fake_agents, "_judged_said", False)  # once in a process
    RAN.clear()
    jay = FakeJay().script(
        [
            reads([{"number": "A-1"}]),
            calls(capacity, line="L1", orders=[{"number": "A-1"}]),
            gives(Plan("L9", Decimal("8"))),
            gives(GOOD),
        ]
    )
    run = jay.agents.run(_planner(), "Plan", key="k")
    events = list(run.events())
    assert events[:1] and events[0].kind == "begun" and events[-1].kind == "ended"
    assert [one.name for one in events if one.name] == ["jay:data", "capacity"]
    assert run.output == GOOD and run.state == "done" and RAN == [("L1", 1)]
    assert run.steps == 4 and run.cost_usd == 0
    assert jay.agents.get(run.id).output == {"line": "L1", "total": "8"}  # by an id: plain
    assert jay.agents.run(_planner(), "Plan", key="k").id == run.id and len(RAN) == 1
    with pytest.raises(Refused, match="key"):
        jay.agents.run(_planner(), "Other", key="k")
    jay.agents.run(_planner(), "Plan")
    FakeJay().script([gives(GOOD)]).agents.run(_planner(), "Plan")
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert said == ["jay: FakeJay judges no figure of a result"]


def test_a_question_is_answered_by_the_script_or_by_the_program() -> None:
    jay = FakeJay().script(
        [asks("Which line?", why="It decides the plan."), replies("L1"), gives(GOOD)]
    )
    assert jay.agents.run(_planner(), "Plan").output == GOOD

    jay = FakeJay().script([asks("Which line?", why="It decides the plan."), gives(GOOD)])
    run = jay.agents.run(_planner(), "Plan")
    assert run.state == "waiting" and run.question is not None
    with pytest.raises(NotReady):
        run.wait(timeout=1)
    seen = []
    for event in run.events():
        seen.append(event.kind)
        if event.kind == "waits" and run.question:
            assert run.question.text == "Which line?"
            assert run.answer(run.question, "L1") is True
    assert "answered" in seen and run.output == GOOD


def test_a_question_nobody_answers_fails_the_test() -> None:
    run = (
        FakeJay()
        .script([asks("Which?", why="It decides the plan."), gives(GOOD)])
        .agents.run(_planner(), "Plan")
    )
    with pytest.raises(AssertionError, match="waits for an answer"):
        run.output  # noqa: B018


def test_a_stopped_task() -> None:
    run = (
        FakeJay()
        .script([asks("Which?", why="It decides the plan."), gives(GOOD)])
        .agents.run(_planner(), "Plan")
    )
    run.stop()
    with pytest.raises(RunStopped):
        run.output  # noqa: B018


def test_three_rounds_of_telling_then_not_met() -> None:
    bad = Plan("L9", Decimal("8"))
    jay = FakeJay().script([gives(bad)] * 3 + [gives(GOOD)])
    assert jay.agents.run(_planner(), "Plan").output == GOOD
    with pytest.raises(AssertionError, match=r"ended.*still has gives"):
        FakeJay().script([gives(bad)] * 4 + [gives(GOOD)]).agents.run(_planner(), "Plan")
    run = FakeJay().script([gives(bad)] * 4).agents.run(_planner(), "Plan")
    with pytest.raises(NotMet, match="not_l9") as caught:
        run.output  # noqa: B018
    assert run.unfinished_output == bad and "SECRET" not in str(caught.value)
    assert caught.value.lines[0].says == "SECRET-WORDS not that line"
    short = FakeJay().script([gives(bad)]).agents.run(_planner(), "Plan")
    assert short.state == "not_met"


@pytest.mark.parametrize(
    "steps, said",
    [
        ([calls(other)], r"calls other.*planner has capacity"),
        ([replies("yes")], r"replies.*asked nothing"),
        ([calls(capacity, line=3, orders=[])], r"capacity.*line"),
        ([gives(GOOD), gives(GOOD)], r"ended.*still has gives"),
        ([], r"ends without gives"),
    ],
)
def test_a_step_nobody_expected_fails_the_test_with_both_named(steps: list[Any], said: str) -> None:
    with pytest.raises(AssertionError, match=said):
        FakeJay().script(steps).agents.run(_planner(), "Plan")


@pytest.mark.parametrize("step", [reads([]), asks("Which?", why="It decides the plan.")])
def test_an_ability_the_agent_does_not_use(step: Any) -> None:
    with pytest.raises(AssertionError, match=r"planner does not use"):
        FakeJay().script([step, gives(GOOD)]).agents.run(_planner(capacity), "Plan")


def test_a_fake_with_no_script_or_a_slug() -> None:
    with pytest.raises(AssertionError, match="script"):
        FakeJay().agents.run(_planner(), "Plan")
    with pytest.raises(AssertionError, match="Agent object"):
        FakeJay().script([gives(GOOD)]).agents.run("planner", "Plan")


@dataclass
class Stop:
    line: str
    day: date


@dataclass
class Capacity:
    hours: int
    free: int


class _BaseModel:
    """In pydantic's place, which the package does not have."""

    def __init_subclass__(cls) -> None:
        dataclass(cls)

    def two_stops_on_one_line(self) -> bool:
        return False


class _OwnDatabase:
    def lines(self) -> list[str]:
        return ["L1"]

    def capacity(self, orders: list[Any], line: str) -> Capacity:
        return Capacity(len(orders), 8)


def test_the_planners_example_runs_word_for_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = (Path(__file__).parents[1] / "planner_example.txt").read_text(encoding="utf-8")
    (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")
    names: dict[str, Any] = {
        "__name__": "example",
        "__file__": str(tmp_path / "agent.py"),
        "BaseModel": _BaseModel,  # none of these has an import in the example
        "Decimal": Decimal,
        "date": date,
        "Capacity": Capacity,
        "Stop": Stop,
        "own_database": _OwnDatabase(),
    }

    class Scripted(FakeJay):
        """Its script is written once the example has said its function and class."""

        @property
        def agents(self) -> Any:
            plan = names["Plan"]([Stop("L1", date(2027, 1, 4))], 1, Decimal("6"))
            rows = [{"number": "A-1"}]
            self.script([calls(names["capacity"], line="L1", orders=rows), gives(plan)])
            return super().agents

    monkeypatch.setattr(jay_sdk, "Jay", Scripted)
    exec(compile(source, "planner.py", "exec"), names)
    assert names["run"].state == "done"
    out = capsys.readouterr().out
    assert "capacity" in out and "Plan(stops=" in out


WROTE: list[str] = []


@tool(effect="read", returns=())
def book(line: str) -> int:
    """Books a line."""
    WROTE.append(line)
    return 1


@tool(effect="read", returns=())
def broken() -> int:
    """Says no."""
    raise ToolError("No such line")


def _asking(**more: Any) -> Agent[Plan]:
    return Agent(
        "planner", description="Plans.", instructions="Plan.",
        tools=[book, ask_person("role:lead")], output=Plan, ask_first=[book], **more,
    )  # fmt: skip


@pytest.mark.parametrize("word, ran", [(YES, ["L1"]), (NO, [])])
def test_an_ask_first_function_waits_for_a_yes(word: str, ran: list[str]) -> None:
    WROTE.clear()
    jay = FakeJay().script([calls(book, line="L1"), replies(word), gives(GOOD)])
    assert jay.agents.run(_asking(), "Plan").output == GOOD and ran == WROTE


def test_the_program_may_say_the_yes_and_nothing_runs_before_it() -> None:
    WROTE.clear()
    run = FakeJay().script([calls(book, line="L1"), gives(GOOD)]).agents.run(_asking(), "Plan")
    asked = run.question
    assert asked is not None and asked.about == "call" and WROTE == []
    assert asked.choices == (YES, NO) and asked.text.endswith("line: L1")
    with pytest.raises(Refused, match="choice"):
        run.answer(asked, "yes")
    assert run.answer(asked, YES) is True and WROTE == ["L1"]
    assert run.answer(asked, YES) is True and run.answer(asked, NO) is False


def test_a_script_over_the_steps_ends_as_failed() -> None:
    planner = _asking(limits=Limits(steps=1))
    jay = FakeJay().script([asks("Which?", why="It decides the plan."), replies("L1"), gives(GOOD)])
    run = jay.agents.run(planner, "Plan")
    assert run.state == "failed" and run.reason == "too_many_steps"
    with pytest.raises(RunFailed, match="too_many_steps"):
        run.output  # noqa: B018


def test_a_question_over_the_limit_fails_the_test() -> None:
    steps = [
        asks("a", why="It decides the plan."),
        replies("1"),
        asks("b", why="It decides the plan."),
        replies("2"),
        gives(GOOD),
    ]
    with pytest.raises(AssertionError, match="1 question"):
        FakeJay().script(steps).agents.run(_asking(limits=Limits(questions=1)), "Plan")


def test_a_tool_error_is_what_the_agent_is_told() -> None:
    jay = FakeJay().script([calls(broken), gives(GOOD)])
    run = jay.agents.run(_planner(broken), "Plan")
    assert [one.text for one in run.transcript() if one.who == "jay"] == ["No such line"]


@dataclass
class Ruled:
    total: int

    def __post_init__(self) -> None:
        if self.total < 0:
            raise ValueError("SECRET-RULE")


@pytest.mark.parametrize("given", [{"total": "x"}, {"other": 1}])
def test_what_does_not_fit_the_class_is_sent_back(given: Any) -> None:
    agent = Agent("planner", description="P.", instructions="P.", output=Ruled)
    run = FakeJay().script([gives(given)]).agents.run(agent, "Plan")
    assert run.state == "not_met"


def test_a_classs_own_rule_and_a_lost_field_say_result_does_not_fit() -> None:
    agent = Agent("planner", description="P.", instructions="P.", output=Ruled)
    run = FakeJay().script([gives({"total": -1})]).agents.run(agent, "Plan")
    with pytest.raises(JayError) as caught:
        run.output  # noqa: B018
    assert caught.value.code == "result_does_not_fit" and "SECRET" not in str(caught.value)
    jay = FakeJay().script([gives(GOOD)])
    first = jay.agents.run(_planner(), "Plan", key="k")

    @dataclass
    class Later:
        line: str
        total: Decimal
        day: str

    newer = Agent("planner", description="P.", instructions="P.", output=Later)
    first._agent = newer  # the class as it is in the program that reads the result later
    with pytest.raises(JayError, match="day"):
        first.output  # noqa: B018


@pytest.mark.parametrize("why", ["", "  ", "x" * 1001])
def test_a_question_without_a_why_asks_nobody(why: str) -> None:
    jay = FakeJay().script([asks("Which?", why=why), gives(GOOD)])
    with pytest.raises(AssertionError, match="why"):
        jay.agents.run(_planner(), "Plan")


def test_the_why_stands_with_the_question_and_a_step_says_how_it_ended() -> None:
    jay = FakeJay().script([asks("Which?", why="Two lines are free"), gives(GOOD)])
    run = jay.agents.run(_planner(), "Plan")
    assert run.question and run.question.why == "Two lines are free"
    run.answer(run.question, "L1")
    assert {one.outcome for one in run.events() if one.kind == "step_ended"} == {"done"}


@dataclass
class Shares:
    by_line: dict[str, int]


@dataclass
class Sum:
    total: int
    share: Worked[int]


@tool(effect="read", returns=())
def doubled(total: int) -> Sum:
    """Gives back what it was given, and one of its own."""
    return Sum(total, total * 2)


def _one(output: type, *tools: Any) -> Agent[Any]:
    return Agent("one", description="P.", instructions="P.", output=output, tools=tools)


@pytest.mark.parametrize(
    "result, words",
    [
        (Shares({"k" * 201: 1}), "a key under result.by_line is longer than 200 characters"),
        (Shares({f"line {n}" + "x" * 180: n for n in range(1500)}), "over 262,144 bytes"),
    ],
    ids=["a long key", "too long"],
)
def test_a_result_jay_does_not_take_costs_no_round(result: Shares, words: str) -> None:
    agent = _one(Shares)
    again = [gives(result)] * 5
    run = FakeJay().script([*again, gives(Shares({"L1": 1}))]).agents.run(agent, "Plan")
    assert run.state == "done"
    assert sum(words in turn.text for turn in run.transcript()) == 5


def test_a_number_a_function_only_gave_back_is_not_found() -> None:
    agent = _one(Sum, doubled)
    echo = [calls(doubled, total=40), gives(Sum(40, 40))]
    run = FakeJay().script(echo).agents.run(agent, "Plan")
    assert run.state == "not_met"
    with pytest.raises(NotMet) as caught:
        run.output  # noqa: B018
    assert [(line.field, line.says) for line in caught.value.lines] == [("total", ONLY_GIVEN)]


@pytest.mark.parametrize(
    "steps, total",
    [
        ([reads([{"total": 40}]), calls(doubled, total=40)], 40),  # a read holds it
        ([calls(doubled, total=40), calls(doubled, total=20)], 40),  # the second works it out
        ([calls(doubled, total=4)], 4),  # a small number is not refused
    ],
    ids=["read", "worked out by a function", "small"],
)
def test_a_number_that_has_another_source_passes(steps: list[Any], total: int) -> None:
    agent = _one(Sum, doubled, data)
    run = FakeJay().script([*steps, gives(Sum(total, 0))]).agents.run(agent, "Plan")
    assert run.state == "done"


def test_a_script_says_that_approved_queries_were_read() -> None:
    agent = _one(Sum, data, queries)
    script = [reads([], queries=True), reads([]), gives(Sum(1, 0))]
    run = FakeJay().script(script).agents.run(agent, "Plan")
    named = [one.name for one in run.events() if one.kind == "called"]
    assert named == ["jay:queries", "jay:data"]
    assert [turn.name for turn in run.transcript() if turn.name] == ["queries", "data"]


@dataclass
class Terms:
    days: Literal[30, 60, 90]
    later: Literal[30, 60] | None


@tool(effect="read", returns=())
def terms(days: int) -> Terms:
    """Gives the days back."""
    return Terms(30, None) if days == 30 else Terms(60, 60)


def test_one_of_the_classs_own_choices_is_no_figure() -> None:
    agent = _one(Terms, terms)
    steps = [calls(terms, days=30), gives(Terms(30, None))]
    assert FakeJay().script(steps).agents.run(agent, "Plan").state == "done"
    steps = [calls(terms, days=60), gives(Terms(60, 60))]
    assert FakeJay().script(steps).agents.run(agent, "Plan").state == "done"


@pytest.mark.parametrize("checked", [True, False], ids=["a check", "no check"])
def test_a_class_that_refuses_the_value_ends_as_a_server_ends_it(
    checked: bool, caplog: pytest.LogCaptureFixture
) -> None:
    agent = Agent("planner", description="P.", instructions="P.", output=Ruled)

    if checked:

        @agent.check
        def holds(value: Ruled) -> None:
            """Holds."""

    run = FakeJay().script([gives({"total": -1})]).agents.run(agent, "Plan")
    events = list(run.events())
    if not checked:
        assert run.state == "done"
        return
    assert (run.state, run.reason) == ("failed", "check_broke")
    assert events[-1].kind == "ended" and events[-1].name == "holds"
    assert run.check == "holds"
    with pytest.raises(RunFailed, match="the check holds"):
        run.output  # noqa: B018
    assert "ValueError" in caplog.text
    said = caplog.text + repr(events) + repr([turn.text for turn in run.transcript()])
    assert "SECRET-RULE" not in said


@pytest.mark.parametrize(
    "result, words",
    [
        (Shares({"k" * 201: 1}), "a key under result.by_line is longer than 200 characters"),
        (Shares({f"line {n}" + "x" * 180: n for n in range(1500)}), "over 262,144 bytes"),
    ],
    ids=["a long key", "too long"],
)
def test_a_script_that_ends_on_a_result_not_taken_says_why(result: Shares, words: str) -> None:
    with pytest.raises(AssertionError, match=words):
        FakeJay().script([gives(result)]).agents.run(_one(Shares), "Plan")


def test_an_answer_of_blanks_and_a_question_the_task_never_asked() -> None:
    asking = [asks("Which line?", why="It decides the plan."), gives(GOOD)]
    run = FakeJay().script(asking).agents.run(_planner(), "Plan")
    assert run.question is not None
    with pytest.raises(Refused, match="not blank") as error:
        run.answer(run.question, "  ")
    assert error.value.code == "invalid_request"
    with pytest.raises(Refused, match="no such question") as error:
        run.answer("11111111-1111-1111-1111-111111111111", "L1")
    assert (error.value.code, error.value.status) == ("question_unknown", 404)
