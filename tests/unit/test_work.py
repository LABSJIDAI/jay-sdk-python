"""A check may know how the result was reached, and a trial holds Jay's sizes."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from serving import Serving, serving

import jay_sdk
from jay_sdk import (
    Agent,
    JayError,
    Limits,
    Refused,
    Rows,
    Tool,
    ToolError,
    TryAgain,
    Work,
    Worked,
    testing,
    tool,
)
from jay_sdk._sizes import MAX_DECLARED
from jay_sdk._work import read_work, sent_work
from jay_sdk.abilities import Ability, ask_person
from jay_sdk.testing import FakeJay, asks, calls, gives, replies


@dataclass
class Invoice:
    number: str
    amount: Worked[Decimal]
    due: date


@dataclass
class Table:
    rows: list[Invoice]
    safety: bool


DUE = date(2026, 1, 31)
ROWS = [Invoice("A-1", Decimal(5), DUE)]


@tool(effect="read", returns=())
def check_invoices(due: date) -> list[Invoice]:
    """The invoices that are due."""
    return [Invoice("A-1", Decimal(5), due)]


@tool(effect="read", returns=())
def refuses(line: str) -> int:
    """Says no."""
    raise ToolError("No such line")


@tool(effect="read", returns=())
def long_text() -> str:
    """A long text."""
    return "x" * 60_000


def _agent(seen: list[Work] | None = None, **more: Any) -> Agent[Table]:
    said: dict[str, Any] = {
        "tools": [
            check_invoices,
            refuses,
            long_text,
            ask_person("role:quality"),
            ask_person("role:lead"),
        ],
        **more,
    }
    agent = Agent("clerk", description="Checks.", instructions="Check.", output=Table, **said)

    @agent.check
    def quality_is_asked(table: Table, work: Work) -> None:
        """Quality is asked where safety may be in it."""
        if seen is not None:
            seen.append(work)
        if table.safety and not any(one.to == "quality" for one in work.questions):
            raise TryAgain("Ask quality")

    @agent.check
    def the_table_is_ours(table: Table, work: Work) -> None:
        """The table is what check_invoices gave back."""
        gave = [one.result for one in work.calls if one.tool == "check_invoices" and one.ok]
        if not gave or table.rows != gave[-1]:
            raise TryAgain("Give the table as check_invoices gave it")

    return agent


def _lines(run: Any) -> list[str]:
    return [one.text for one in run.transcript() if one.who == "jay" and one.name is None]


def test_a_check_sees_the_calls_and_the_questions() -> None:
    seen: list[Work] = []
    jay = FakeJay().script(
        [
            gives(Table(ROWS, safety=True)),
            calls(check_invoices, due="2026-01-31"),
            calls(refuses, line="L9"),
            asks("Safe?", why="It decides the plan.", to="role:quality"),
            replies("SECRET-YES"),
            gives(Table(ROWS, safety=True)),
        ]
    )
    run = jay.agents.run(_agent(seen), "Check")
    assert _lines(run) == [
        "quality_is_asked: Ask quality\nthe_table_is_ours: Give the table as check_invoices gave it"
    ]
    assert run.state == "done"
    work = seen[-1]
    assert [(one.tool, one.arguments, one.ok, one.result) for one in work.calls] == [
        ("check_invoices", {"due": DUE}, True, ROWS),
        ("refuses", {"line": "L9"}, False, None),
    ]
    assert [(one.to, one.answered) for one in work.questions] == [("quality", True)]
    assert work.whole
    assert "A-1" not in repr(work) and "L9" not in repr(work)


def test_a_call_that_was_not_allowed_gave_nothing() -> None:
    seen: list[Work] = []
    steps = [calls(check_invoices, due="2026-01-31"), replies(False), gives(Table([], False))]
    FakeJay().script(steps).agents.run(_agent(seen, ask_first=[check_invoices]), "Check")
    [one] = seen[0].calls
    assert (one.ok, one.result, seen[0].questions) == (False, None, ())


@pytest.mark.parametrize("to", [None, "role:nobody"])
def test_a_script_says_whom_of_two_roles_it_asks(to: str | None) -> None:
    jay = FakeJay().script(
        [asks("Which?", why="It decides the plan.", to=to), replies("x"), gives(Table([], False))]
    )
    with pytest.raises(AssertionError, match="quality, lead"):
        jay.agents.run(_agent(), "Check")


@pytest.mark.parametrize(
    "step, many, kept",
    [(calls(refuses, line="L"), 101, 100), (calls(long_text), 20, 17)],
    ids=["100 calls", "1 MB"],
)
def test_the_oldest_calls_go_where_there_are_too_many(step: Any, many: int, kept: int) -> None:
    seen: list[Work] = []
    agent = _agent(seen, limits=Limits(steps=200))
    FakeJay().script([step] * many + [gives(Table([], False))]).agents.run(agent, "Check")
    assert (len(seen[0].calls), seen[0].whole) == (kept, False)


def test_serve_reads_the_work_that_jay_sends(jay_side: Serving) -> None:
    seen: list[Work] = []
    work = {
        "calls": [
            {
                "tool": "check_invoices",
                "arguments": {"due": "2026-01-31"},
                "ok": True,
                "result": [{"number": "A-1", "amount": "5", "due": "2026-01-31"}],
            }
        ],
        "questions": [{"to": "quality", "answered": False}],
        "whole": False,
    }
    output = {"rows": work["calls"][0]["result"], "safety": False}  # type: ignore[index]
    with serving(jay_side, [], agents=[_agent(seen)]):
        for name in ("the_table_is_ours", "quality_is_asked"):
            call = jay_side.queue_check("clerk", name, output, work=work)
            assert jay_side.ended(call) == {"outcome": "done"}
    [got] = seen
    assert got.calls[0].result == ROWS and got.calls[0].arguments == {"due": DUE}
    assert not got.whole and not got.questions[0].answered


def three(table: Table, work: Work, more: int) -> None:
    """Three."""


def second_is_not_work(table: Table, work: dict[str, Any]) -> None:
    """Second."""


@pytest.mark.parametrize("function", [three, second_is_not_work])
def test_a_second_parameter_is_work_alone(function: Callable[..., Any]) -> None:
    with pytest.raises(JayError, match="Work") as error:
        _agent().check(function)
    assert error.value.code == "shape_refused"


def test_a_task_over_8000_characters_is_refused() -> None:
    jay = FakeJay().script([gives(Table(ROWS, False))])
    with pytest.raises(Refused, match="8,000") as error:
        jay.agents.run(_agent(), "x" * 8001)
    assert (error.value.code, error.value.status) == ("invalid_request", 422)
    jay.agents.run(_agent(), "x" * 8000)


def test_an_answer_over_1000_characters_is_refused() -> None:
    jay = FakeJay().script(
        [asks("Which?", why="It decides the plan.", to="role:lead"), gives(Table([], False))]
    )
    run = jay.agents.run(_agent(), "Check")
    assert run.question is not None
    with pytest.raises(Refused, match="1,000"):
        run.answer(run.question, "x" * 1001)


def test_a_result_over_256_kb_is_not_taken_and_costs_no_round() -> None:
    big = [Invoice("A" * 100, Decimal(1), DUE)] * 2000
    steps = [gives(Table(big, False))] * 5
    jay = FakeJay().script([*steps, gives(Table([], False))])
    run = jay.agents.run(_many(1)[0], "Check")
    assert run.state == "done"


def _many(n: int, instructions: str = "Do.") -> list[Agent[Table]]:
    return [
        Agent(f"a-{i}", description="Does.", instructions=instructions, output=Table)
        for i in range(n)
    ]


def test_serve_holds_the_projects_ten_agents_and_the_bodys_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeJay().serve(agents=_many(10))
    with pytest.raises(Refused, match="10 agents") as error:
        FakeJay().serve(agents=_many(11))
    assert error.value.code == "too_many_agents"
    tools = []
    for n in range(20):

        def one(a: str) -> str:
            """One."""
            return a

        one.__name__, one.__doc__ = f"f{n}", "y" * 400
        tools.append(tool(effect="read", returns=())(one))
    large = [
        Agent(
            f"a-{i}",
            description="Does.",
            instructions="\n" + "\x01" * 30_000,  # six bytes each, in JSON
            tools=tools,
            output=Table,
        )
        for i in range(10)
    ]
    FakeJay().serve(agents=large)  # 1.8 MB
    assert MAX_DECLARED == 8 * 1048576
    monkeypatch.setattr(testing, "MAX_DECLARED", 1048576)  # no real set reaches Jay's own
    with pytest.raises(Refused, match="declarations are over") as error:
        FakeJay().serve(agents=large)
    assert error.value.code == "payload_too_large"


@pytest.mark.parametrize(
    "changed", ["instructions", "description"], ids=["instructions", "description"]
)
def test_a_key_stands_for_its_words_not_for_the_agents_version(changed: str) -> None:
    def made(**said: str) -> Agent[Table]:
        words: dict[str, Any] = {"description": "Checks.", "instructions": "Check.", **said}
        return Agent("clerk", output=Table, **words)

    jay = FakeJay().script([gives(Table([], False))])
    run = jay.agents.run(made(), "Check", key="night")
    # as Jay: the task that is there, also after a deploy that changed the agent
    assert jay.agents.run(made(**{changed: "Another."}), "Check", key="night").id == run.id
    with pytest.raises(Refused, match="key") as error:
        jay.agents.run(made(), "Check again", key="night")
    assert error.value.code == "key_used"


@tool(effect="read", returns=())
def count(rows: Rows) -> int:
    """Counts rows."""
    return len(rows)


@pytest.mark.parametrize(
    "rows, ran",
    [
        ([{"n": Decimal(1)}] * 10_000, True),
        ([{"n": Decimal(1)}] * 10_001, False),
        ([{"n": "x" * 9_000_000}], False),
    ],
    ids=["10,000 rows", "over 10,000", "over 8 MB"],
)
def test_a_script_hands_over_no_set_that_jay_would_not(
    rows: list[dict[str, Any]], ran: bool
) -> None:
    seen: list[Work] = []
    agent = _agent(seen, tools=[count])
    FakeJay().script([calls(count, rows=rows), gives(Table([], False))]).agents.run(agent, "Go")
    assert [one.ok for one in seen[0].calls] == [ran]


@dataclass
class Picky:
    n: int

    def __post_init__(self) -> None:
        raise ValueError("SECRET")


@tool(effect="read", returns=())
def picky() -> Picky:
    """Gives what does not load back."""
    raise NotImplementedError


@tool(effect="read", returns=())
def paged(line: str, page: int = 3, tags: list[str] | None = None) -> int:
    """One page."""
    return page


def _sent(tool_name: str, arguments: dict[str, Any], result: Any) -> dict[str, Any]:
    call = {"tool": tool_name, "arguments": arguments, "ok": True, "result": result}
    return {"calls": [call], "questions": [], "whole": True}


def test_a_result_that_does_not_load_back_is_kept_as_it_was_sent() -> None:
    [one] = read_work(_sent("picky", {}, {"n": 1}), [picky]).calls
    assert (one.ok, one.result) == (True, {"n": 1})


def test_an_argument_left_out_has_the_functions_default() -> None:
    [one] = read_work(_sent("paged", {"line": "L1"}, 3), [paged]).calls
    assert one.arguments == {"line": "L1", "page": 3, "tags": None}


def test_a_call_and_a_question_have_names_to_say() -> None:
    assert {"WorkCall", "WorkQuestion"} <= set(jay_sdk.__all__)


def test_the_same_agent_with_its_sets_in_another_order_is_the_same_agent() -> None:
    def made(turn: int) -> Agent[Table]:
        both: list[Tool[..., Any]] = [check_invoices, refuses]
        every: list[Tool[..., Any] | Ability] = [*both, ask_person("role:a"), ask_person("role:b")]
        agent = Agent(
            "clerk",
            description="Checks.",
            instructions="Check.",
            output=Table,
            tools=every[::turn],
            ask_first=both[::turn],
            kinds=("price", "salary")[::turn],
        )

        def one(table: Table) -> None:
            """One."""

        def two(table: Table) -> None:
            """Two."""

        for check in (one, two)[::turn]:
            agent.check(check)
        return agent

    jay = FakeJay().script([gives(Table([], False))])
    run = jay.agents.run(made(1), "Check", key="night")
    assert jay.agents.run(made(-1), "Check", key="night").id == run.id


def test_a_call_whose_result_was_cut_says_so() -> None:
    sent = {
        "calls": [
            {"tool": "check_invoices", "arguments": {"due": "2026-01-31"}, "ok": True,
             "result": None, "cut": True},
            {"tool": "refuses", "arguments": {"line": "L1"}, "ok": False, "result": None},
        ],
        "questions": [],
        "whole": False,
    }  # fmt: skip
    first, second = read_work(sent, [check_invoices, refuses]).calls
    assert (first.ok, first.result, first.cut, second.cut) == (True, None, True, False)


def test_the_result_takes_its_room_from_the_work() -> None:
    call = {"tool": "refuses", "arguments": {"line": "x" * 1000}, "ok": True, "result": 1}
    many = [call] * 100
    assert sent_work(many, [], "")["whole"]
    kept = sent_work(many, [], "x" * 1_000_000)
    assert not kept["whole"] and 0 < len(kept["calls"]) < 50


def test_a_task_of_blanks_is_refused() -> None:
    jay = FakeJay().script([gives(Table([], False))])
    with pytest.raises(Refused, match="not blank") as error:
        jay.agents.run(_agent(), " \n ")
    assert (error.value.code, error.value.status) == ("invalid_request", 422)
