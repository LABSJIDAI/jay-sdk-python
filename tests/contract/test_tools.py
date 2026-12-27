"""The package's definitions against what Jay takes and refuses (`contract/tools.json`)."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

import pytest

from jay_sdk import JayError, Rows, tool

TOOLS = json.loads((Path(__file__).parents[2] / "contract" / "tools.json").read_text("utf-8"))


@dataclass
class LineStatus:
    line: str
    running: bool
    since: datetime


@dataclass
class Quote:
    total: Decimal
    lines: int


class Stop(TypedDict):
    line: str
    hours: float


@dataclass
class Capacity:
    needed: Decimal
    free: Decimal


@tool(effect="read", returns=())
def line_status(line: str) -> LineStatus:
    """Current state of a production line."""
    raise NotImplementedError


@tool(effect="read", returns=("price",), seconds=45, at_once=2)
def quote(
    customer: Annotated[str, "The customer's code"],
    day: date,
    currency: Literal["TRY", "EUR"] = "TRY",
    limit: int | None = None,
) -> Quote:
    """The price a customer pays on a day.

    This second paragraph is for whoever reads the code.
    """
    raise NotImplementedError


@tool(effect="read", returns=())
def stops(week: int) -> list[Stop]:
    """Planned stops
    of a week."""
    raise NotImplementedError


@tool(effect="read", returns=())
def capacity(orders: Rows, line: str) -> Capacity:
    """Hours each open order needs on a line, and the hours the line has."""
    raise NotImplementedError


titled = tool(effect="read", returns=(), name="line_status", title="Line status")(
    line_status.around(lambda f: f)
)
MADE: list[Any] = [line_status, quote, stops, capacity, titled]


@pytest.mark.parametrize(
    "made, good", list(zip(MADE, TOOLS["good"], strict=True)), ids=[one.name for one in MADE]
)
def test_a_function_is_sent_as_the_contract_has_it(made: Any, good: dict[str, Any]) -> None:
    assert made.definition() == good["definition"]


def _declare(definition: dict[str, Any]) -> Callable[[], object]:
    """The contract's refused definition, written as a developer would write it."""

    def function(line: str) -> LineStatus:
        raise NotImplementedError

    function.__doc__ = definition["description"]
    said = {
        k: definition[k]
        for k in ("effect", "returns", "name", "seconds", "title")
        if k in definition
    }
    return lambda: tool(**said)(function)


# Jay alone can know these: its scan of words, and a shape that no function of ours can make.
JAY_ONLY = {"words that give orders", "a shape that is no object", "a field Jay does not know",
            "a title that gives orders"}  # fmt: skip


@pytest.mark.parametrize("refused", TOOLS["refused"], ids=lambda r: r["case"])
def test_what_the_package_can_know_fails_at_import(refused: dict[str, Any]) -> None:
    declare = _declare(refused["definition"])
    if refused["case"] in JAY_ONLY:
        declare()
        pytest.skip("the package takes it: Jay alone refuses it")
    with pytest.raises(JayError) as error:
        declare()
    assert error.value.code == refused["code"]
    assert refused["field"] in str(error.value)


def test_the_limits_are_the_contracts() -> None:
    from jay_sdk import _tool

    limits = TOOLS["limits"]
    assert _tool.NAME.pattern == limits["name"]
    assert limits["name_characters"] == _tool.MAX_NAME
    assert limits["description_characters"] == _tool.MAX_DESCRIPTION
    assert _tool.MAX_SHAPE == limits["input_schema_bytes"] == limits["output_schema_bytes"]
    assert limits["seconds"] == _tool.MAX_SECONDS
    assert limits["at_once"] == _tool.MAX_AT_ONCE
    assert limits["title_characters"] == _tool.MAX_TITLE
    assert list(_tool.KINDS) == TOOLS["kinds"]
    assert sorted(_tool.TAKEN) == sorted(TOOLS["taken_names"])
