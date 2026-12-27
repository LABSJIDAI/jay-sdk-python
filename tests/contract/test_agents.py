"""The package's agents against what Jay takes and refuses (`contract/agents.json`)."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from jay_sdk import Agent, JayError, Limits, Rows, Worked, tool
from jay_sdk.abilities import Ability, ask_person, data, forecast, queries, reports, stock

AGENTS = json.loads((Path(__file__).parents[2] / "contract" / "agents.json").read_text("utf-8"))


@dataclass
class Capacity:
    needed: Decimal
    free: Decimal


@dataclass
class Stop:
    line: str
    day: date
    reason: str


@dataclass
class Plan:
    stops: list[Stop]
    open_orders: int
    total_hours: Worked[Decimal]


@dataclass
class Endless:
    stops: "Endless"
    open_orders: int
    total_hours: Worked[Decimal]


@tool(effect="read", returns=())
def capacity(orders: Rows, line: str) -> Capacity:
    """Hours each open order needs on a line, and the hours the line has."""
    raise NotImplementedError


def _said(**over: Any) -> dict[str, Any]:
    """The maintenance planner, as a developer writes it."""
    said: dict[str, Any] = {
        "slug": "maintenance-planner",
        "description": "Plans next week's maintenance: which line, which day, how long.",
        "instructions": "Look first at the hours the open orders bring to each line.",
        "tools": [capacity, data, ask_person("role:maintenance-lead")],
        "output": Plan,
        "limits": Limits(steps=60, hours=2, usd=3),
    }
    return {**said, **over}


def _planner(**over: Any) -> Agent[Any]:
    said = _said(**over)
    planner: Agent[Any] = Agent(said.pop("slug"), **said)

    @planner.check
    def one_stop_a_day(plan: Plan) -> None:
        """One stop a day on a line."""

    return planner


def _reader() -> Agent[Any]:
    return Agent(**_said(slug="order-reader", tools=[queries]))


DAY = ("choosing-the-day", "Which day a line is stopped.")
FARTHEST = "Stop the line whose next delivery is farthest away."


def _skill(name: str = DAY[0], description: str = DAY[1], body: str = FARTHEST) -> str:
    return f"---\nname: {name}\ndescription: {json.dumps(description)}\n---\n{body}\n"


def _skilled(*files: str, **over: Any) -> Agent[Any]:
    with TemporaryDirectory() as folder:
        for number, text in enumerate(files):
            (Path(folder) / str(number)).mkdir()
            (Path(folder) / str(number) / "SKILL.md").write_text(text, "utf-8")
        return _planner(skills=folder, **over)


def _everything() -> Agent[Any]:
    body = "Order the week's deliveries by line. " + FARTHEST
    planner = _skilled(
        _skill(body=body),
        tools=[capacity, data, ask_person("role:maintenance-lead"), forecast, reports],
        model="strong",
        effort="high",
        done_when=[
            "Every stop has a line, a day and a reason.",
            "No order that is due that week is late because of a stop.",
        ],
        conversations=True,
    )

    @planner.on_error
    def told(name: str, arguments: object, error: BaseException) -> None:
        pass

    @planner.before_tool
    def look(name: str, arguments: object) -> None:
        pass

    return planner


def _own_stock() -> Agent[Any]:
    own = tool(effect="read", returns=(), name="stock")(capacity.around(lambda f: f))
    function: Any = own
    function._definition["description"] = capacity.definition()["description"]
    return _planner(tools=[own, stock])


GOOD: dict[str, Callable[[], Agent[Any]]] = {
    "everything that came with conversations": _everything,
    "the company's own `stock` beside Jay's": _own_stock,
    "the maintenance planner": _planner,
    "no function, no check, approved queries alone": _reader,
    "asks before a call": lambda: _planner(ask_first=[capacity]),
    "the name people read": lambda: _planner(title="Bak\u0131m plan\u0131"),
}


@pytest.mark.parametrize("good", AGENTS["good"], ids=lambda g: g["case"])
def test_an_agent_is_sent_as_the_contract_has_it(good: dict[str, Any]) -> None:
    wanted = json.loads(json.dumps(good["definition"]))
    # a class's own words stand there, which a dataclass says none of (test_worked has them)
    del wanted["output_schema"]["description"]
    assert GOOD[good["case"]]().definition() == wanted


def _writes() -> object:
    def capacity(line: str) -> str:
        """Hours."""
        return line

    return Agent(**_said(tools=[tool(effect="write", returns=())(capacity)]))  # type: ignore[arg-type]


def _named_as_jays() -> object:
    def data(line: str) -> str:
        """Hours."""
        return line

    return Agent(**_said(tools=[tool(effect="read", returns=())(data)]))


def _twice() -> object:
    again = tool(effect="read", returns=(), name="capacity")(capacity.around(lambda f: f))
    return Agent(**_said(tools=[capacity, again]))


@tool(effect="read", returns=())
def stops(week: int) -> int:
    """Planned stops."""
    return week


def done_when(plan: Plan) -> None:
    """Every stop has a reason."""


def _hooked_twice() -> None:
    planner = _planner()
    for _ in range(2):

        @planner.before_tool
        def look(name: str, arguments: object) -> None:
            pass


REFUSED: dict[str, Callable[[], object]] = {
    "no words of what it does": lambda: Agent(**_said(description=" ")),
    "a title of 81 characters": lambda: Agent(**_said(title="x" * 81)),
    "a title with no letter or digit": lambda: Agent(**_said(title="!!!")),
    "no instructions": lambda: Agent(**_said(instructions="")),
    "instructions over 32 KB": lambda: Agent(**_said(instructions="x" * 32769)),
    "a function that writes": _writes,
    "a function named as one of Jay's": _named_as_jays,
    "two functions of one name": _twice,
    "an ability Jay does not have": lambda: Agent(**_said(tools=[Ability("web")])),
    "a person's name in place of a role": lambda: Agent(
        **_said(tools=[ask_person("role:Ayşe Demir")])
    ),
    "asks first for a function it does not have": lambda: Agent(**_said(ask_first=[stops])),
    "more steps than a version may say": lambda: Agent(**_said(limits=Limits(steps=201))),
    "a sum as a number": lambda: Agent(**_said(limits=Limits(usd=3.0))),  # type: ignore[arg-type]
    "a result that is no record": lambda: Agent(**_said(output=str)),
    "a class that names itself": lambda: Agent(**_said(output=Endless)),
    "a kind Jay does not know": lambda: Agent(**_said(kinds=["wages"])),
    "a check named as Jay's own": lambda: _planner().check(done_when),
    "an eleventh line of done_when": lambda: _planner(done_when=[f"Line {n}." for n in range(11)]),
    "a line of done_when over 200 characters": lambda: _planner(done_when=["x" * 201]),
    "an empty line of done_when": lambda: _planner(done_when=[" "]),
    "an unseen character in a line of done_when": lambda: _planner(
        done_when=["Every stop has a day\u200b."]
    ),
    "a model by its name": lambda: _planner(model="opus"),
    "an effort Jay does not know": lambda: _planner(effort="max"),
    "a hook said twice": _hooked_twice,
    "conversations that is no yes or no": lambda: _planner(conversations="yes"),
    "two skills of one name": lambda: _skilled(_skill(), _skill(description="Another.")),
    "a skill with a name that is none": lambda: _skilled(_skill(name="Choosing the day")),
    "a skill with no words of what it is for": lambda: _skilled(_skill(description=" ")),
    "a skill with nothing in it": lambda: _skilled(_skill(body=" ")),
    "an unseen character in a skill": lambda: _skilled(_skill(body="Stop the line\u202e.")),
    "a skill with a field Jay does not know": lambda: _skilled(
        _skill().replace("---\nname", "---\nfiles: day.py\nname")
    ),
    "a skill over 32 KB": lambda: _skilled(_skill(body="x" * 32769)),
    "skills over 128 KB together": lambda: _skilled(
        *(_skill(name=f"skill-{n}", body="x" * 30000) for n in range(5))
    ),
    "an ability with a role that takes none": lambda: _planner(
        tools=[Ability("forecast", "maintenance-lead")]
    ),
}


# nothing written here can send these: test_names has what Jay's refusal says
UNWRITABLE = {
    "a field Jay does not know",
    "a field of a function Jay does not know",
    "a field of an ability Jay does not know",
    "a field of a check Jay does not know",
    "a limit Jay does not know",
    "a hook Jay does not know",
}


@pytest.mark.parametrize("refused", AGENTS["refused"], ids=lambda r: r["case"])
def test_what_the_contract_refuses_is_refused_as_it_is_written(refused: dict[str, Any]) -> None:
    if refused["case"] in UNWRITABLE:
        pytest.skip("nothing written here can send it: test_names has what Jay's refusal says")
    if refused["case"] == "a title that gives orders":
        pytest.skip("Jay alone knows which words give orders")
    with pytest.raises(JayError) as error:
        REFUSED[refused["case"]]()
    assert error.value.code == refused["code"]
    field = refused["field"]
    # a function and the limits are refused where they are written, before the agent has them
    if refused["case"] not in ("a function that writes", "a function named as one of Jay's"):
        assert (field.split(".")[1] if field.endswith(".limits") else field) in str(error.value)


def test_the_limits_are_the_contracts() -> None:
    from jay_sdk import _agent, _skills, _tool

    limits = AGENTS["limits"]
    assert limits["functions"] == _agent.MAX_FUNCTIONS
    assert limits["checks"] == _agent.MAX_CHECKS
    assert limits["roles"] == _agent.MAX_ROLES
    assert limits["description_characters"] == _tool.MAX_DESCRIPTION
    assert limits["instructions_bytes"] == _agent.MAX_INSTRUCTIONS
    assert limits["output_schema_bytes"] == _agent.MAX_OUTPUT_SCHEMA
    assert limits["done_when"] == _agent.MAX_DONE_WHEN
    assert limits["done_when_characters"] == _agent.MAX_DONE_WHEN_CHARACTERS
    assert limits["skills"] == _skills.MAX_SKILLS
    assert limits["skill_bytes"] == _skills.MAX_SKILL_BYTES
    assert limits["skills_bytes"] == _skills.MAX_SKILLS_BYTES
    for name in ("steps", "hours", "usd", "questions", "wait_days"):
        default, most = (Decimal(one) for one in limits[name])
        assert Decimal(getattr(Limits(), name)) == default
        assert _agent.MOST[name] == most
