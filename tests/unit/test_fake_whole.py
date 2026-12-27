"""`FakeJay` plays the second reading of a result, a skill and an ability as Jay writes them."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from jay_sdk import Agent, Line, NotReady, TryAgain
from jay_sdk.abilities import ask_person, data, forecast, stock
from jay_sdk.testing import FakeJay, asks, gives, judges, reads_skill, replies, uses


@dataclass
class Note:
    text: str


def _agent(folder: Path, **more: Any) -> Agent[Note]:
    (folder / "1").mkdir(exist_ok=True)
    (folder / "1" / "SKILL.md").write_text(
        "---\nname: week\ndescription: How.\n---\n\nMondays first.\n", "utf-8"
    )
    said: dict[str, Any] = {"tools": [data, forecast], "skills": folder}
    said["done_when"] = ["Each stop has its reason", "No Fridays"]
    said.update(more)
    return Agent("planner", description="P.", instructions="P.", output=Note, **said)


def _run(agent: Agent[Note], *steps: Any) -> Any:
    run = FakeJay().script(list(steps)).agents.run(agent, "Plan")
    run.wait(timeout=1)
    return run


def _said(run: Any) -> list[tuple[str, str | None, str]]:
    return [(turn.who, turn.name, turn.text) for turn in run.transcript() if turn.who != "model"]


def _called(run: Any) -> list[tuple[str | None, str | None]]:
    return [(one.name, one.outcome) for one in run.events(after=0) if one.kind == "called"]


def test_a_skill_is_read_once_and_an_ability_gives_the_scripts_rows(tmp_path: Path) -> None:
    rows = [{"week": "1", "hours": Decimal(40)}]
    run = _run(
        _agent(tmp_path),
        reads_skill("week"),
        reads_skill("week"),
        uses(forecast, rows),
        gives(Note("done")),
        judges("holds", "holds"),
    )
    assert run.state == "done" and run.steps == 4
    assert _called(run) == [("skill:week", None), ("jay:forecast", None), ("done_when", "held")]
    first, again, forecasted = _said(run)
    assert first == ("jay", "skill", "Mondays first.")
    assert again[2] == "You have read it: it stands above."
    assert forecasted == ("jay", "forecast", str(rows))


@pytest.mark.parametrize(
    ("verdicts", "outcome", "told"),
    [
        (("holds", "not"), "not_held", "done_when: No Fridays"),
        (("cannot_tell", "holds"), "cant_tell", "done_when: cannot tell: Each stop has its reason"),
        (
            ("not_read",),
            "cant_tell",
            "done_when: Not read: Each stop has its reason\ndone_when: Not read: No Fridays",
        ),
    ],
)
def test_a_line_that_does_not_pass_sends_the_result_back(
    tmp_path: Path, verdicts: tuple[str, ...], outcome: str, told: str
) -> None:
    run = _run(
        _agent(tmp_path),
        gives(Note("a")),
        judges(*verdicts),
        gives(Note("b")),
        judges("holds", "holds"),
    )
    assert run.state == "done" and run.output == Note("b")
    assert _called(run) == [("done_when", outcome), ("done_when", "held")]
    assert _said(run) == [("jay", None, told)]


def test_after_three_times_back_the_task_is_not_met(tmp_path: Path) -> None:
    again = [gives(Note("a")), judges("not", "holds")]
    run = _run(_agent(tmp_path), *again * 4)
    assert run.state == "not_met" and run.unfinished_output == Note("a")
    assert run._snap.unfinished is not None
    assert run._snap.unfinished["lines"] == (
        Line(None, "done_when", "Each stop has its reason", "not_held"),
    )


def test_checks_and_the_reading_are_counted_together(tmp_path: Path) -> None:
    agent = _agent(tmp_path)

    @agent.check
    def long_enough(note: Note) -> None:
        """Long."""
        if len(note.text) < 2:
            raise TryAgain("Longer")

    short = [gives(Note("a"))] * 3
    run = _run(agent, *short, gives(Note("ab")), judges("not", "holds"))
    assert run.state == "not_met"
    short = [gives(Note("ab")), judges("not", "holds")]
    run = _run(agent, *short, *[gives(Note("a"))] * 3)
    assert run.state == "not_met"
    assert [line.says for line in run._snap.unfinished["lines"]] == [
        "Longer",
        "Not read: Each stop has its reason",
        "Not read: No Fridays",
    ]


def test_a_result_too_long_to_be_read_asks_for_no_verdict(tmp_path: Path) -> None:
    run = _run(
        _agent(tmp_path), gives(Note("a" * 64_000)), gives(Note("b")), judges("holds", "holds")
    )
    assert run.state == "done"
    assert _called(run) == [("done_when", "cant_tell"), ("done_when", "held")]


def test_the_length_counts_each_answer_with_its_question(tmp_path: Path) -> None:
    long = Note("a" * 63_975)  # with "yes" alone it is short enough to be read
    run = _run(
        _agent(tmp_path, tools=[ask_person("role:lead")]),
        asks("Sure?", why="x"),
        replies("yes"),
        gives(long),
        gives(Note("b")),
        judges("holds", "holds"),
    )
    assert _called(run)[1] == ("done_when", "cant_tell")


def test_judges_behind_a_result_too_long_to_be_read(tmp_path: Path) -> None:
    long = gives(Note("a" * 64_000))
    with pytest.raises(AssertionError, match="too long to be read"):
        _run(_agent(tmp_path), long, judges("holds", "holds"))
    run = _run(
        _agent(tmp_path), long, judges("not_read"), gives(Note("b")), judges("holds", "holds")
    )
    assert run.state == "done"


@pytest.mark.parametrize(
    ("step", "why"),
    [
        (reads_skill("month"), "month"),
        (uses(stock, []), "stock"),
        (uses(data, []), "reads"),
        (judges("holds"), "2"),
    ],
)
def test_a_script_that_uses_what_the_agent_does_not_declare_is_told_at_once(
    tmp_path: Path, step: Any, why: str
) -> None:
    fake = FakeJay().script([asks("Sure?", why="x"), replies("yes"), step])
    with pytest.raises(AssertionError, match=why):
        fake.agents.run(_agent(tmp_path, tools=[data, forecast]), "Plan")


def test_a_verdict_is_never_made_up(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="judges"):
        _run(_agent(tmp_path), gives(Note("a")))
    with pytest.raises(AssertionError, match="judges"):
        _run(_agent(tmp_path, done_when=[]), gives(Note("a")), judges("holds"))
    with pytest.raises(ValueError, match="cannot_tell"):
        judges("yes")


def test_jay_dev_shows_each_new_step_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from jay_sdk._agent_shown import shown

    run = _run(
        _agent(tmp_path),
        reads_skill("week"),
        uses(forecast, []),
        gives(Note("a")),
        judges("holds", "holds"),
    )
    monkeypatch.setenv("JAY_DEV_PID", "1")
    shown(run)
    lines = capsys.readouterr().err.splitlines()
    for line in ("called skill:week", "called jay:forecast", "called done_when"):
        assert f"jay dev: {line}" in lines


# An example of an agent, as its developer writes it; `FakeJay` stands where `Jay` does.
EXAMPLE = (Path(__file__).parent / "planner_done_example.txt").read_text("utf-8")


def test_the_planners_example_runs_with_its_done_when_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from pydantic import BaseModel

    from jay_sdk.testing import calls

    caplog.set_level(logging.ERROR)

    class Stop(BaseModel):
        line: str
        reason: str

    @dataclass
    class Capacity:
        needed: Decimal
        free: Decimal

    class Own:
        def lines(self) -> list[str]:
            return ["L1"]

        def capacity(self, orders: list[dict[str, Any]], line: str) -> Capacity:
            return Capacity(Decimal(sum(one["hours"] for one in orders)), Decimal(40))

    class Base(BaseModel):
        def two_stops_on_one_line(self) -> bool:
            stops: list[Stop] = self.stops  # type: ignore[attr-defined]
            return len({one.line for one in stops}) != len(stops)

    asked: list[tuple[str, dict[str, Any]]] = []

    def before(name: str, arguments: Mapping[str, Any]) -> None:
        asked.append((name, dict(arguments)))

    (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")

    def script() -> FakeJay:
        stop = {"line": "L1", "reason": "the orders leave it room"}
        plan = {"stops": [stop], "open_orders": 1, "total_hours": "6"}
        counted = calls(program["capacity"], orders=[{"hours": 6}], line="L1")
        back = [gives(plan), judges("not"), gives(plan), judges("holds")]
        return FakeJay().script([counted, *back])

    program: dict[str, Any] = {
        "__file__": str(tmp_path / "agent.py"),
        "__name__": "planner",
        "own_database": Own(),
        "Capacity": Capacity,
        "Stop": Stop,
        "BaseModel": Base,
        "Decimal": Decimal,
    }
    declared, ran = EXAMPLE.split("run = jay.agents.run")
    exec(compile(declared.replace("jay = Jay()", ""), "planner.py", "exec"), program)
    program["planner"].before_tool(before)
    program["jay"] = script()
    exec(compile("run = jay.agents.run" + ran, "planner.py", "exec"), program)
    run = program["run"]
    assert run.state == "done" and run.output.open_orders == 1
    assert asked == [("capacity", {"line": "L1"})]
    assert _called(run) == [("capacity", None), ("done_when", "not_held"), ("done_when", "held")]


def _two(folder: Path) -> Agent[Note]:
    return _agent(folder, done_when=[], conversations=True)


def test_each_task_a_program_begins_plays_its_own_steps(tmp_path: Path) -> None:
    agent = _two(tmp_path)
    jay = FakeJay().script([gives(Note("one"))], [gives(Note("two"))], [gives(Note("three"))])
    first = jay.agents.run(agent, "A", key="a")
    assert jay.agents.run(agent, "A", key="a").id == first.id  # found by its key: takes no steps
    talk = jay.agents.conversation(agent)
    assert [first.output.text, talk.run("B").output.text, talk.run("C").output.text] == [
        "one",
        "two",
        "three",
    ]
    with pytest.raises(AssertionError, match="steps for 3 tasks, and 4 were begun"):
        jay.agents.run(agent, "D")
    jay.script([gives(Note("again"))])  # one task's steps: each task plays them, as before
    assert [jay.agents.run(agent, word).output.text for word in "EF"] == ["again", "again"]
    with pytest.raises(AssertionError, match="steps for 2 tasks, and 3 were begun"):
        jay.script([gives(Note("x"))], [gives(Note("y"))])
        for word in "GHI":
            jay.agents.run(agent, word)


def test_a_task_that_does_not_begin_takes_no_steps(tmp_path: Path) -> None:
    jay = FakeJay().script([reads_skill("none")], [gives(Note("two"))])
    with pytest.raises(AssertionError, match="no skill none"):
        jay.agents.run(_two(tmp_path), "A")
    with pytest.raises(AssertionError, match="no skill none"):  # its steps are still the next
        jay.agents.run(_two(tmp_path), "B")


def test_the_fakes_events_end_at_their_time(tmp_path: Path) -> None:
    run = (
        FakeJay()
        .script([asks("Which day?", why="Two are free")])
        .agents.run(
            _agent(tmp_path, tools=[ask_person("role:lead")], done_when=[], skills=None), "Plan"
        )
    )
    seen: list[str] = []
    with pytest.raises(NotReady, match="waits for person"):
        for event in run.events(timeout=1):
            seen.append(event.kind)
    assert "waits" in seen
