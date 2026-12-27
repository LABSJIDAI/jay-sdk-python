"""`FakeJay`: a company's own tests, with no key and no network."""

import dataclasses
import inspect
import io
import re
import socket
import sys
import threading
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.request import Request

import pytest

from jay_sdk import (
    Agent,
    InvalidArguments,
    Jay,
    JayError,
    NotWhole,
    QueryUnknown,
    Rows,
    RunFailed,
    Stopped,
    Tool,
    ToolContext,
    ToolError,
    UnverifiedAnswer,
    tool,
)
from jay_sdk.testing import FakeJay, FakeRun, asks, calls, gives, replies

PROGRAM = "finance__night-invoices"


def test_a_run_is_recorded_with_its_outcome_note_and_cost() -> None:
    jay = FakeJay()
    assert jay.runs == []
    with jay.track(PROGRAM) as run:
        run.note("first")
        run.note("42\ninvoices\x00 sent")
        run.cost(usd="0.40")
        run.cost(usd=0.02)
    assert run.id
    with pytest.raises(ZeroDivisionError), jay.track("finance__day"):
        raise ZeroDivisionError
    assert jay.runs == [
        FakeRun(PROGRAM, "succeeded", "42 invoices sent", Decimal("0.42")),
        FakeRun("finance__day", "failed", None, None),
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        jay.runs[0].outcome = "failed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("raised", "outcome"),
    [(SystemExit(0), "succeeded"), (SystemExit(3), "failed"), (KeyboardInterrupt(), "failed")],
)
def test_how_the_work_left_is_the_outcome(raised: BaseException, outcome: str) -> None:
    jay = FakeJay()
    with pytest.raises(type(raised)) as caught, jay.track(PROGRAM):
        raise raised
    assert caught.value is raised and jay.runs[0].outcome == outcome


def test_the_rules_of_note_and_cost_are_the_same() -> None:
    jay = FakeJay()
    with jay.track(PROGRAM) as run:
        run.note("\x00" * 5 + "ş" * 300)
        run.cost(usd=-1)  # left out, as by `Jay`
    assert jay.runs[0] == FakeRun(PROGRAM, "succeeded", "ş" * 200, None)


def test_a_stopped_program_does_not_run() -> None:
    jay = FakeJay(stopped=[PROGRAM])
    with pytest.raises(Stopped) as caught, jay.track(PROGRAM):
        pytest.fail("the body ran")
    assert caught.value.code == "stopped"
    assert jay.runs == [FakeRun(PROGRAM, "stopped", None, None)]
    with jay.track("finance__day"):
        pass
    assert jay.runs[1].outcome == "succeeded"


def test_one_name_is_not_a_collection_of_names() -> None:
    with pytest.raises(TypeError):
        FakeJay(stopped=PROGRAM)


def test_a_run_id_and_one_block_one_run() -> None:
    jay = FakeJay()
    block = jay.track(PROGRAM, run_id="night.1")
    with block as run:
        pass
    assert run.id == "night.1"
    with pytest.raises(RuntimeError), block:
        pass
    with jay.track(PROGRAM, run_id="no good") as other:
        pass
    assert other.id != "no good"
    assert len(jay.runs) == 2


def test_no_socket_thread_or_disk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("used")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(threading.Thread, "start", forbidden)
    monkeypatch.setenv("JAY_REPORT_KEY", "not a key")
    jay = FakeJay()
    with jay.track(PROGRAM) as run:
        run.note("x")
    assert jay.runs[0].note == "x"
    assert list(tmp_path.iterdir()) == []


def main(jay: Jay) -> None:
    """A company's program, typed with the real client."""
    with jay.track(PROGRAM) as run:
        run.note("done")


def test_it_is_a_jay() -> None:
    jay = FakeJay(stopped=["finance__day"])
    main(jay)  # mypy takes it
    assert isinstance(jay, Jay) and jay.runs[0].note == "done"
    assert repr(jay) == "FakeJay(stopped=['finance__day'])"


def test_what_it_does_not_know_fails_and_calls_nothing() -> None:
    with pytest.raises(AttributeError):
        FakeJay()._post("/x", {})


@pytest.mark.parametrize("program", ["", None, 7, b"finance__night"])
def test_a_program_that_would_never_report_does_not_pass(program: str) -> None:
    jay = FakeJay()
    with pytest.raises(ValueError, match="program"), jay.track(program):
        pytest.fail("the body ran")
    assert jay.runs == []


def test_track_is_the_same_call() -> None:
    assert inspect.signature(FakeJay.track) == inspect.signature(Jay.track)


def test_the_fake_has_every_public_method_of_the_real_one() -> None:
    public = {name for name in dir(Jay) if not name.startswith("_")}
    assert public == {"track", "query", "queries", "ask", "serve", "stop", "agents"}
    public -= {"script"}
    assert public <= set(vars(FakeJay))


def test_the_fake_reads_what_the_test_wrote() -> None:
    jay = FakeJay(answers={"open_orders": [{"number": "A-1", "total": Decimal("2")}]})
    result = jay.query("open_orders", due=date(2026, 1, 2))
    assert result.rows() == [{"number": "A-1", "total": Decimal("2")}]
    assert result.whole and not result.sample
    assert jay.reads == [("open_orders", {"due": "2026-01-02"})]
    assert [q.key for q in jay.queries()] == ["open_orders"]
    with pytest.raises(QueryUnknown, match="other"):
        jay.query("other")
    with pytest.raises(InvalidArguments):
        jay.query("open_orders", least=1.5)


def test_the_fake_takes_its_columns_from_all_rows() -> None:
    whole = [{"number": "A-1", "due": None}, {"due": None, "number": "A-2"}]
    assert FakeJay(answers={"q": whole}).query("q").rows()[1] == {"number": "A-2", "due": None}
    later: list[dict[str, Any]] = [{"number": "A-1"}, {"number": "A-2", "due": 1}]
    for rows in (later, [{"a": 1, "due": 2}, {"a": 1}]):
        with pytest.raises(ValueError, match=r"row .*due"):
            FakeJay(answers={"q": rows}).query("q")


@tool(effect="read", returns=())
def capacity(orders: Rows, line: str, since: date, context: ToolContext) -> str:
    """Hours open on a line."""
    return f"{line} {len(orders)} {since.year} {context.environment}"


def test_a_tool_runs_in_the_same_process() -> None:
    jay = FakeJay()
    said = jay.call(capacity, orders=[{"no": 1}], line="3", since="2026-01-31")
    assert said == "3 1 2026 test"
    with pytest.raises(ToolError, match="line"):
        jay.call(capacity, orders=[], line=3, since="2026-01-31")


def test_a_value_in_the_wrong_form_says_the_form() -> None:
    jay = FakeJay()
    with pytest.raises(ToolError, match=r'since: a date as text, as "2026-01-31", is wanted'):
        jay.call(capacity, orders=[], line="3", since=date(2026, 1, 31))

    @tool(effect="read", returns=())
    def logged(at: datetime) -> str:
        """A moment."""
        return ""

    with pytest.raises(ToolError, match=r'as text, as "2026-01-31T10:00:00Z", is wanted'):
        jay.call(logged, at=datetime(2026, 1, 31, 10))


def test_the_fake_plays_a_part_of_a_read_and_made_up_rows() -> None:
    answers: dict[str, list[dict[str, Any]]] = {"q": [{"n": 1}], "p": [{"n": 2}]}
    jay = FakeJay(answers=answers, part=["q"], sample=["p"])
    cut = jay.query("q")
    assert (cut.whole, cut.why_part, cut.sample) == (False, "rows", False)
    with pytest.raises(NotWhole) as caught:
        cut.rows()
    assert caught.value.why == "rows" and cut.rows(part=True) == [{"n": 1}]
    made = jay.query("p")
    assert made.whole and made.sample and made.rows() == [{"n": 2}]
    assert [query.sample for query in jay.queries()] == [False, True]


@pytest.mark.parametrize("word", ["part", "sample"])
def test_the_fake_refuses_a_part_of_no_answer(word: str) -> None:
    given: dict[str, Any] = {word: "q"}
    with pytest.raises(TypeError, match=word):
        FakeJay(answers={"q": []}, **given)
    given = {word: ["other"]}
    with pytest.raises(ValueError, match="other"):
        FakeJay(answers={"q": []}, **given)


ROOT = Path(__file__).parents[2]


def _blocks(page: str) -> list[str]:
    """The Python blocks of a page."""
    text = (ROOT / page).read_text(encoding="utf-8")
    return re.findall(r"^```python\n(.*?)^```$", text, re.M | re.S)


@pytest.mark.parametrize("page", ["README.md", "docs/baslangic.md", "docs/reading.md"])
def test_the_pages_programs_run_as_they_stand(
    page: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each block in the page's order, as a reader saves and runs it, with a `FakeJay` for Jay."""
    made: list[FakeJay] = []

    def fake(**_: object) -> FakeJay:
        jay = FakeJay(answers={"open_orders": [{"number": "A-1"}]})
        jay.answers("Which of this week's orders are late?", "A-1.", rows=[{"number": "A-1"}])
        made.append(jay)
        said = sys._getframe(1).f_globals  # the agent's script names what the block declares
        if "Free" in said:
            free = said["Free"](Decimal("31.5"))
            jay.script([calls(said["line_hours"], line="L1"), gives(free)])
        return jay

    monkeypatch.setattr("jay_sdk.Jay", fake)
    blocks = _blocks(page)
    assert blocks
    for at, source in enumerate(blocks):
        (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")
        program: dict[str, Any] = {"__name__": "__main__", "__file__": str(tmp_path / f"{at}.py")}
        exec(compile(source, page, "exec"), program)
        if "def send_invoices" in source:  # and the test the guide gives for it, after it
            night = ModuleType("night_invoices")
            night.main = program["main"]  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, "night_invoices", night)
            [test] = [b for b in _blocks("docs/behaviour.md") if "night_invoices" in b]
            tried: dict[str, Any] = {}
            exec(compile(test, "behaviour.md", "exec"), tried)
            tried["test_the_run_is_reported"]()
    assert made and (page != "README.md" or "night_invoices" in sys.modules)
    if page == "README.md":
        assert "Free(hours=Decimal('31.5'))" in capsys.readouterr().out


def test_the_readmes_tool_runs() -> None:
    blocks = _blocks("README.md")
    [source] = [block for block in blocks if "@tool" in block and "Agent(" not in block]
    program: dict[str, object] = {"__name__": "readme"}
    exec(compile(source, "README.md", "exec"), program)
    made = program["line_status"]
    assert isinstance(made, Tool)
    assert FakeJay().call(made, line="L1") == {"line": "L1", "running": True, "open_orders": 2}


@pytest.mark.parametrize("page, name", [("README.md", "clerk"), ("docs/agents.md", "planner")])
def test_the_pages_agent_is_one(tmp_path: Path, page: str, name: str) -> None:
    [source] = [block for block in _blocks(page) if f"{name} = Agent(" in block]
    (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")
    program: dict[str, object] = {"__name__": "readme", "__file__": str(tmp_path / "agent.py")}
    exec(compile(source, "README.md", "exec"), program)
    made = program[name]
    assert isinstance(made, Agent)
    FakeJay().serve(agents=[made])


def test_the_pages_agent_with_all_of_them_runs(tmp_path: Path) -> None:
    [source] = [block for block in _blocks("docs/agents.md") if "weekly = Agent(" in block]
    folder = tmp_path / "skills" / "weekly-count"
    folder.mkdir(parents=True)
    head = "---\nname: weekly-count\ndescription: How.\n---\n\nCount Monday to Friday.\n"
    (folder / "SKILL.md").write_text(head, "utf-8")
    program: dict[str, Any] = {"__name__": "weekly", "__file__": str(tmp_path / "agent.py")}
    exec(compile(source, "agents.md", "exec"), program)
    assert program["run"].state == "done"


def test_the_pages_program_with_two_tasks_runs() -> None:
    [source] = [block for block in _blocks("docs/agents.md") if "chooser = Agent(" in block]
    exec(compile(source, "agents.md", "exec"), {"__name__": "two"})


def test_the_pages_trial_and_scheduled_job_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocks = _blocks("docs/agents.md")
    [agent] = [block for block in blocks if "planner = Agent(" in block]
    [trial] = [block for block in blocks if "hours_needed" in block and ".script(" in block]
    [job] = [block for block in blocks if "def morning" in block]
    (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")
    program: dict[str, Any] = {"__name__": "readme", "__file__": str(tmp_path / "agent.py")}
    program.update(date=date, Decimal=Decimal)
    for source in (agent, trial):
        exec(compile(source, "README.md", "exec"), program)
    serve = ModuleType("serve")  # the agent's file, as the job imports it
    serve.planner = program["planner"]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "serve", serve)
    del program["planner"]
    exec(compile(job, "README.md", "exec"), program)
    plan = program["Plan"]([], 1, Decimal(6), Decimal(19), 0)
    counted = calls(program["hours_needed"], orders=[{"hours": Decimal(6)}])
    jay = FakeJay().script(
        [counted, asks("Which day?", why="It decides the plan."), replies("Monday"), gives(plan)]
    )
    program["morning"](jay, tmp_path / "task-id")
    program["morning"](jay, tmp_path / "task-id")
    assert "'stops': []" in capsys.readouterr().out  # by its id: plain data

    class Tomorrow(date):
        @classmethod
        def today(cls) -> "Tomorrow":
            return cls(2999, 1, 1)

    kept = tmp_path / "waits"
    jay = FakeJay().script([counted, asks("Which day?", why="It decides the plan."), gives(plan)])
    program["morning"](jay, kept)
    first = kept.read_text()
    program["date"] = Tomorrow
    program["morning"](jay, kept)  # it waits: nothing new is begun
    assert kept.read_text() == first
    jay.agents.get(first).stop()
    program["morning"](jay, kept)
    assert f"the task {first} ended stopped" in capsys.readouterr().out
    assert kept.read_text() != first


def test_the_pages_task_runs_as_it_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocks = _blocks("docs/agents.md")
    [agent] = [block for block in blocks if "planner = Agent(" in block]
    [given] = [block for block in blocks if "run.events()" in block]
    (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")
    program: dict[str, Any] = {"__name__": "readme", "__file__": str(tmp_path / "agent.py")}
    exec(compile(agent, "agents.md", "exec"), program)
    serve = ModuleType("serve")
    serve.planner = program["planner"]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "serve", serve)
    counted = calls(program["hours_needed"], orders=[{"hours": Decimal(6)}])
    plan = program["Plan"]([], 1, Decimal(6), Decimal(19), 0)
    jay = FakeJay().script([counted, asks("Which day?", why="It decides the plan."), gives(plan)])
    monkeypatch.setattr("jay_sdk.Jay", lambda: jay)
    monkeypatch.setattr("builtins.input", lambda text: "Monday")
    exec(compile(given, "agents.md", "exec"), {"__name__": "given"})
    assert "Plan(stops=[]" in capsys.readouterr().out


def test_the_pages_example_of_a_yes_runs_with_its_test(tmp_path: Path) -> None:
    blocks = _blocks("docs/agents.md")
    [agent] = [block for block in blocks if "chaser = Agent(" in block]
    [tests] = [block for block in blocks if "def test_one_yes_one_letter" in block]
    program: dict[str, Any] = {"__name__": "readme"}
    exec(compile(agent, "agents.md", "exec"), program)
    exec(compile(tests, "agents.md", "exec"), program)
    for name in ("test_one_yes_one_letter", "test_a_no_sends_nothing"):
        (tmp_path / name).mkdir()
        program[name](tmp_path / name)


def test_the_pages_check_refuses_a_total_nobody_counted(tmp_path: Path) -> None:
    blocks = _blocks("docs/agents.md")
    [source] = [block for block in blocks if "planner = Agent(" in block]
    (tmp_path / "instructions.md").write_text("Plan.", encoding="utf-8")
    program: dict[str, Any] = {"__name__": "readme", "__file__": str(tmp_path / "agent.py")}
    exec(compile(source, "README.md", "exec"), program)
    plan = program["Plan"]([], 1, Decimal(999), Decimal(19), 0)
    run = FakeJay().script([gives(plan)]).agents.run(program["planner"], "Plan")
    assert run.state == "not_met"


def test_the_pages_tool_that_calls_a_service_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    [source] = [block for block in _blocks("docs/tools.md") if "urlopen" in block]
    program: dict[str, Any] = {"__name__": "readme"}
    exec(compile(source, "tools.md", "exec"), program)
    monkeypatch.setenv("CARRIER_URL", "https://carrier.example")
    monkeypatch.setenv("CARRIER_KEY", "k")
    asked: list[tuple[str, str | None, float]] = []

    def answers(request: Request, timeout: float) -> io.BytesIO:
        asked.append((request.full_url, request.get_header("Authorization"), timeout))
        assert "Authorization" not in request.headers  # not sent on to where it redirects
        return io.BytesIO(b'{"price": 12.50}')

    program["urlopen"] = answers
    assert FakeJay().call(program["parcel_price"], kilos="3.5") == "12.50"
    assert asked == [("https://carrier.example/price?kg=3.5", "Bearer k", 10)]

    def silent(request: Request, timeout: float) -> io.BytesIO:
        raise TimeoutError

    program["urlopen"] = silent
    with pytest.raises(ToolError, match="does not answer"):
        FakeJay().call(program["parcel_price"], kilos="3.5")


def test_the_fake_answers_what_the_test_gave() -> None:
    assert inspect.signature(FakeJay.ask) == inspect.signature(Jay.ask)
    jay = FakeJay()
    jay.answers("late?", "Two are late.", rows=[{"number": "A-1"}, {"number": "A-2"}])
    asked = jay.ask("late?", key="night:1")
    assert asked.answer == "Two are late." == asked.unverified_answer
    assert asked.rows() == [{"number": "A-1"}, {"number": "A-2"}]
    assert list(asked.progress()) == []
    asked.cancel()
    assert asked.answer
    jay.answers("none?", "None.")
    assert jay.ask("none?").rows() == []


def test_the_fakes_other_outcomes_are_the_real_errors() -> None:
    jay = FakeJay()
    jay.answers("guess?", "About two.", outcome="unverified")
    with pytest.raises(UnverifiedAnswer):
        jay.ask("guess?").answer  # noqa: B018
    assert jay.ask("guess?").unverified_answer == "About two."
    jay.answers("broken?", "no", outcome="failed")
    with pytest.raises(RunFailed):
        jay.ask("broken?").unverified_answer  # noqa: B018


def test_the_fake_has_no_answer_for_another_question() -> None:
    with pytest.raises(JayError) as caught:
        FakeJay().ask("salaries of everyone?")
    assert "salaries" not in f"{caught.value!r}{vars(caught.value)}"
    jay = FakeJay()
    jay.answers("q", "a")
    with pytest.raises(InvalidArguments):
        jay.ask("q", key="no good")
