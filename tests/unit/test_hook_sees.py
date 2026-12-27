"""A hook is given its own copy of what the function gets: the same types, names and values.
What it does with it reaches nothing, and what can be read only once never reaches it."""

import itertools
import logging
import re
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable, Generator, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import GenericAlias
from typing import Annotated, Any, TypedDict

import pydantic.dataclasses
import pytest
import typing_extensions
from cli import until
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    PrivateAttr,
    SecretStr,
    StringConstraints,
    constr,
    create_model,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema
from serving import Serving, serving

from jay_sdk import Agent, JayError, Tool, ToolError, tool


@dataclass
class Plan:
    line: str


def _tool_of(function: Callable[..., Any], **annotations: Any) -> Tool[..., Any]:
    function.__annotations__.update(annotations)
    return tool(effect="read", returns=())(function)


def _ends(
    jay_side: Serving,
    made: Tool[..., Any],
    hooks: dict[str, Callable[..., None]],
    *sent: dict[str, Any],
) -> list[dict[str, Any]]:
    """How each call ends, made by the one agent with these hooks."""
    planner = Agent("planner", description="P.", instructions="P.", output=Plan, tools=[made])
    for kind, hook in hooks.items():
        getattr(planner, kind)(hook)
    ends = []
    with serving(jay_side, [], agents=[planner]):
        until(lambda: made.name in jay_side.digests and "planner" in jay_side.agent_digests)
        for arguments in sent:
            call = jay_side.queue(
                made.name,
                arguments,
                digest=jay_side.digests[made.name],
                agent="planner",
                agent_digest=jay_side.agent_digests["planner"],
            )
            ends.append(jay_side.ended(call))
    return ends


counter = itertools.count(1)


@dataclass
class Where:
    plant: str = "all"
    number: int = field(default_factory=lambda: next(counter))
    since: date = date(2026, 1, 31)


class Ask(TypedDict, total=False):
    where: Where


@dataclass
class Untrue:
    note: str = None  # type: ignore[assignment]


class Filter(BaseModel):
    region: str = Field("all", exclude=True)
    unit: str = Field("kg", serialization_alias="Unit")
    code: str = "x"
    taken: str = Field("t", validation_alias="Taken")
    key: SecretStr = SecretStr("k")

    @field_serializer("code")
    def masked(self, value: str) -> str:
        return "**"


class Stripped(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    word: str


class Upper(BaseModel):
    word: Annotated[str, AfterValidator(str.upper)]


class Every(BaseModel):
    plants: list[str]

    @field_validator("plants")
    @classmethod
    def all_of_them(cls, plants: list[str]) -> list[str]:
        return plants or ["P1", "P2"]


class Before(BaseModel):
    unit: str

    @model_validator(mode="before")
    @classmethod
    def kilos(cls, data: Any) -> Any:
        return {**data, "unit": "kg"}


class After(BaseModel):
    unit: str

    @model_validator(mode="after")
    def kilos(self) -> "After":
        self.unit = "kg"
        return self


@dataclass
class Posted:
    word: str

    def __post_init__(self) -> None:
        self.word = self.word.upper()


class Line(BaseModel):
    n: int
    word: str


class Sorted(BaseModel):
    lines: list[Line]

    @field_validator("lines")
    @classmethod
    def by_n(cls, lines: list[Line]) -> list[Line]:
        return sorted(lines, key=lambda one: one.n)


@pydantic.dataclasses.dataclass
class Plant:
    plant: str = Field(default="all", alias="werk")


class Around(BaseModel):
    at: Plant = Field(default_factory=lambda: Plant())


class Unchecked(BaseModel):
    price: Decimal = 0  # type: ignore[assignment]


class Queue(BaseModel):
    lines: deque[Line]
    seen: set[str] = set()


class Werk(typing_extensions.TypedDict):
    werk: Annotated[str, Field(alias="Werk")]


class Aliased(BaseModel):
    at: Werk


class Skipped(BaseModel):
    hidden: SkipJsonSchema[str] = "all"


LINE = {"n": 1, "word": "a"}

# every row of the three attacks: the type, what is sent, what a hook reads off it
ROWS: dict[str, tuple[Any, Any, Callable[[Any], Any], Any]] = {
    "decimal": (Decimal, "1001.5", lambda one: one > 1000, True),
    "dataclass": (Where, {"plant": "P1"}, lambda one: one.since, date(2026, 1, 31)),
    "list": (GenericAlias(list, Where), [{}], lambda one: one[0].plant, "all"),
    "dict": (GenericAlias(dict, (str, Where)), {"a": {}}, lambda one: one["a"].plant, "all"),
    "typed_dict": (Ask, {"where": {}}, lambda one: one["where"].plant, "all"),
    "untrue_default": (Untrue, {}, lambda one: one.note, None),
    "excluded": (Filter, {}, lambda one: one.region, "all"),
    "excluded_sent": (Filter, {"region": "north"}, lambda one: one.region, "north"),
    "serialization_alias": (Filter, {"unit": "t"}, lambda one: one.unit, "t"),
    "serializer": (Filter, {"code": "c"}, lambda one: one.code, "c"),
    "validation_alias": (Filter, {"Taken": "s"}, lambda one: one.taken, "s"),
    "secret": (Filter, {}, lambda one: one.key.get_secret_value(), "k"),
    "secret_sent": (Filter, {"key": "s3"}, lambda one: one.key.get_secret_value(), "s3"),
    "in_a_list": (GenericAlias(list, Filter), [{}], lambda one: one[0].region, "all"),
    "in_a_dict": (
        GenericAlias(dict, (str, Filter)),
        {"a": {}},
        lambda one: one["a"].region,
        "all",
    ),
    "stripped": (Stripped, {"word": "SECRET "}, lambda one: one.word, "SECRET"),
    "upper": (Upper, {"word": "secret"}, lambda one: one.word, "SECRET"),
    "empty_is_all": (Every, {"plants": []}, lambda one: one.plants, ["P1", "P2"]),
    "before": (Before, {"unit": "t"}, lambda one: one.unit, "kg"),
    "after": (After, {"unit": "t"}, lambda one: one.unit, "kg"),
    "post_init": (Posted, {"word": "secret"}, lambda one: one.word, "SECRET"),
    "sorted": (
        Sorted,
        {"lines": [{"n": 2, "word": "b"}, LINE]},
        lambda one: [line.word for line in one.lines],
        ["a", "b"],
    ),
    "optional_constrained": (PositiveInt | None, 2, lambda one: one, 2),
    "list_constrained": (list[PositiveInt], [2], lambda one: one, [2]),
    "constr": (GenericAlias(list, constr(max_length=3)), ["ab"], lambda one: one, ["ab"]),
    "constraints": (
        Annotated[str, StringConstraints(max_length=3)] | None,
        "ab",
        lambda one: one,
        "ab",
    ),
    "pydantic_dataclass": (Around, {"at": {"werk": "P1"}}, lambda one: type(one.at), Plant),
    "unchecked_default": (Unchecked, {}, lambda one: type(one.price), int),
    "deque": (Queue, {"lines": [LINE]}, lambda one: one.lines[0].word, "a"),
    "set": (Queue, {"lines": [], "seen": ["a"]}, lambda one: one.seen, {"a"}),
    "aliased_typed_dict": (Aliased, {"at": {"Werk": "P1"}}, lambda one: one.at["werk"], "P1"),
    "skip_json_schema": (Skipped, {}, lambda one: one.hidden, "all"),
}


@pytest.mark.parametrize(("hint", "sent", "read", "value"), ROWS.values(), ids=list(ROWS))
def test_the_hooks_value_is_what_the_function_gets(
    jay_side: Serving,
    hint: Any,
    sent: Any,
    read: Callable[[Any], Any],
    value: Any,
) -> None:
    got: list[Any] = []
    seen: list[Any] = []

    def look(one: str) -> str:
        """Looks."""
        got.append(one)
        return "ok"

    def before(name: str, arguments: Mapping[str, Any]) -> None:
        seen.append(arguments["one"])
        if len(seen) == 2:
            raise ToolError("No")

    made = _tool_of(look, one=hint)
    given = {"one": sent}
    ends = _ends(jay_side, made, {"before_tool": before}, given, given)
    assert ends == [{"outcome": "done", "result": "ok"}, {"outcome": "failed", "error": "No"}]
    [function_has] = got  # the refused call did not run
    hook_has = seen[0]
    assert type(hook_has) is type(function_has) and hook_has == function_has
    assert read(hook_has) == read(function_has) == value
    if isinstance(function_has, (list, dict, BaseModel)):
        assert hook_has is not function_has


class Box(BaseModel):
    words: list[str]
    word: str
    by: dict[str, int]


@pytest.mark.parametrize("word", ["w", "broken"])
def test_nothing_a_hook_does_reaches_the_function_or_the_next_hook(
    jay_side: Serving, word: str
) -> None:
    got: list[Any] = []
    later: list[Any] = []
    whole = Box(words=["a"], word=word, by={"a": 1})

    def look(one: Box) -> str:
        """Looks."""
        got.append(one.model_copy(deep=True))
        one.words.append("by the function")
        if one.word == "broken":
            raise KeyError
        return "ok"

    def before(name: str, arguments: Any) -> None:
        arguments["one"].words.append("b")
        arguments["one"].word = "other"
        arguments["one"].by["b"] = 2
        del arguments["one"]

    def then(name: str, arguments: Any, more: object) -> None:
        later.append(arguments["one"].model_copy(deep=True))
        arguments.clear()

    made = tool(effect="read", returns=())(look)
    hooks: dict[str, Callable[..., None]] = {
        "before_tool": before,
        "after_tool": then,
        "on_error": then,
    }
    _ends(jay_side, made, hooks, {"one": whole.model_dump()})
    assert got == [whole] and later == [whole]


Lazy = typing_extensions.TypeAliasType("Lazy", Iterable[str])


class Words(typing_extensions.TypedDict):
    words: Iterable[str]


ONCE = {
    "iterable": Iterable[str],
    "generator": Generator[str, None, None],
    "in_a_typed_dict": Words,
    "behind_an_alias": Lazy,
}


def _reader(hint: Any, got: list[Any]) -> Tool[..., Any]:
    def look(one: str) -> str:
        """Looks."""
        part = one.part  # type: ignore[attr-defined]
        got.append(list(part["words"] if isinstance(part, dict) else part))
        return "ok"

    return _tool_of(look, one=create_model("Holds", part=(hint, ...)))


def _once(hint: Any) -> dict[str, Any]:
    return {"one": {"part": {"words": ["a"]} if hint is Words else ["a"]}}


@pytest.mark.parametrize("kind", ["before_tool", "after_tool", "on_error"])
@pytest.mark.parametrize("hint", ONCE.values(), ids=list(ONCE))
def test_what_is_read_only_once_never_reaches_a_hook(
    jay_side: Serving, hint: Any, kind: str
) -> None:
    got: list[Any] = []
    hooked: list[Any] = []
    hooks: dict[str, Callable[..., None]] = {kind: lambda *given: hooked.append(given)}
    [end] = _ends(jay_side, _reader(hint, got), hooks, _once(hint))
    assert end["outcome"] == "arguments_refused"
    assert end["error"].startswith("one: ") and "list[...]" in end["error"]
    assert got == [] and hooked == []


@pytest.mark.parametrize("hint", ONCE.values(), ids=list(ONCE))
def test_a_tool_without_hooks_reads_it_as_before(jay_side: Serving, hint: Any) -> None:
    got: list[Any] = []
    [end] = _ends(jay_side, _reader(hint, got), {}, _once(hint))
    assert end["outcome"] == "done" and got == [["a"]]


class Locked(BaseModel):
    _lock: Any = PrivateAttr(default_factory=threading.Lock)
    word: str = "SECRET-WORD"


def test_what_cannot_be_copied_is_said_with_its_cause_to_the_developer(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    def look(one: Locked) -> str:
        """Looks."""
        return "ok"

    made = tool(effect="read", returns=())(look)
    hooks: dict[str, Callable[..., None]] = {"before_tool": lambda *given: None}
    [end] = _ends(jay_side, made, hooks, {"one": {}})
    assert end["outcome"] == "arguments_refused"
    assert end["error"].startswith("one: it cannot be copied")
    assert "look: parameter one cannot be copied for the agent's hooks" in caplog.text
    assert "SECRET" not in caplog.text + end["error"]


def test_a_default_that_cannot_be_copied_is_refused_where_the_tool_is_made() -> None:
    default = Locked()

    def look(one: Locked = default) -> str:
        """Looks."""
        return "ok"

    with pytest.raises(JayError) as error:
        tool(effect="read", returns=())(look)
    assert error.value.code == "shape_refused" and "parameter one" in str(error.value)


def test_a_secret_stands_in_nothing_the_package_prints_or_sends(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    def look(one: Filter) -> str:
        """Looks."""
        return "ok"

    def before(name: str, arguments: Mapping[str, Any]) -> None:
        raise RuntimeError(arguments, arguments["one"].key.get_secret_value())

    made = tool(effect="read", returns=())(look)
    sent = {"one": {"key": "s3cr3t"}}
    [end] = _ends(jay_side, made, {"before_tool": before}, sent)
    assert end == {"outcome": "failed"}
    assert "s3cr3t" not in caplog.text + repr((jay_side.declared, jay_side.declared_agents))


def test_the_pages_hook_compares_a_number_and_a_field() -> None:
    page = (Path(__file__).parents[2] / "docs" / "agents.md").read_text(encoding="utf-8")
    blocks = re.findall(r"^```python\n(.*?)^```$", page, re.M | re.S)
    [source] = [block for block in blocks if "before_tool" in block]
    planner = Agent("planner", description="P.", instructions="P.", output=Plan)
    program: dict[str, Any] = {"planner": planner}
    exec(compile(source, "agents.md", "exec"), program)
    look, north = planner._hooks["before_tool"], program["Filter"]("north")
    look("open_amount", {"amount": Decimal(5), "filter": north})
    look("line_hours", {"line": "L1"})
    for amount, where in ((Decimal(1001), north), (Decimal(5), program["Filter"]("south"))):
        with pytest.raises(ToolError):
            look("open_amount", {"amount": amount, "filter": where})


def test_the_package_needs_no_pydantic() -> None:
    program = """
import sys
sys.modules["pydantic"] = sys.modules["pydantic_core"] = None
from dataclasses import dataclass
from decimal import Decimal
from jay_sdk import tool
from jay_sdk._hooks import own_copy

@dataclass
class Ask:
    price: Decimal = Decimal("1.5")

@tool(effect="read", returns=())
def look(one: Ask) -> str:
    \"\"\"Looks.\"\"\"
    return "ok"

assert own_copy("look", look.load({"one": {}})) == {"one": Ask()}
"""
    subprocess.run([sys.executable, "-c", program], check=True)
