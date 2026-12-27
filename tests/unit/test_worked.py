"""The marks of a result's fields, and the shape of a result."""

import importlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, TypedDict

import pytest
from agents import made_agent

from jay_sdk import JayError, Percent, Places, Worked, tool


@dataclass
class Plan:
    total: Worked[Decimal]
    share: Annotated[Decimal, Percent(), Places(2)]
    more: Worked[Decimal] | None = None
    words: Worked[str] = ""
    day: Worked[date] | None = None


class Typed(TypedDict):
    total: Worked[Decimal]
    words: Worked[str]
    day: Worked[date]


TODAY = date(2026, 12, 25)


def _sum_of(plan: Plan, typed: Typed) -> Decimal:  # the strict type check reads this
    one: Decimal = plan.total
    words: str = plan.words + typed["words"]
    year: int = typed["day"].year
    return one + typed["total"] + len(words) * 0 + year * 0 + 1


@pytest.mark.parametrize(
    "output, made",
    [
        (Plan, Plan(Decimal("1.5"), Decimal(2), words="soon", day=TODAY)),
        (Typed, Typed(total=Decimal("1.5"), words="soon", day=TODAY)),
    ],
    ids=["dataclass", "TypedDict"],
)
def test_worked_comes_in_and_goes_out_as_what_it_is(output: Any, made: Any) -> None:
    planner = made_agent(output)
    schema = planner.definition()["output_schema"]
    assert schema["properties"]["total"] == {
        "type": "string",
        "format": "decimal",
        "x-jay-worked": True,
    }
    sent = planner._output.dump(made)
    assert sent["total"] == "1.5"
    back = planner._output.load(sent)
    assert back == made
    got = back if isinstance(back, dict) else vars(back)
    assert isinstance(got["total"], Decimal)
    assert (got["words"], got["day"]) == ("soon", TODAY)
    assert (sent["words"], sent["day"]) == ("soon", "2026-12-25")
    assert schema["properties"]["words"] == {"type": "string", "x-jay-worked": True}
    day = schema["properties"]["day"]
    day = day["anyOf"][0] if "anyOf" in day else day
    assert day == {"type": "string", "format": "date", "x-jay-worked": True}


def test_the_marks_of_a_percentage_and_of_places_and_under_a_null() -> None:
    properties = made_agent(Plan).definition()["output_schema"]["properties"]
    assert properties["share"] == {
        "type": "string",
        "format": "decimal",
        "x-jay-percent": True,
        "x-jay-places": 2,
    }
    assert properties["more"]["anyOf"][0]["x-jay-worked"] is True
    typed = Typed(total=Decimal(2), words="", day=TODAY)
    assert _sum_of(Plan(Decimal(1), Decimal(0)), typed) == 4


@pytest.mark.parametrize("places", [-1, 21, 1.5, True])
def test_places_are_from_0_to_20(places: Any) -> None:
    with pytest.raises(JayError):
        Places(places)


def test_the_marks_and_the_words_of_a_pydantic_class() -> None:
    pydantic = importlib.import_module("pydantic")
    stop = pydantic.create_model("Stop", hours=(Decimal, ...))
    worked: Any = Worked  # of a class made here, which a type checker cannot read
    made = pydantic.create_model(
        "Plan",
        __doc__="The stops of a week.",
        total=(Worked[Decimal], ...),
        share=(Annotated[Decimal, Percent(), Places(1)], ...),
        first=(worked[stop], ...),
        more=(Worked[Decimal] | None, None),
        words=(Worked[str], "soon"),
        day=(Worked[date], TODAY),
    )
    planner = made_agent(made)
    schema = planner.definition()["output_schema"]
    assert schema["description"] == "The stops of a week."
    properties = schema["properties"]
    assert properties["total"]["x-jay-worked"] is True
    assert properties["total"]["format"] == "decimal"
    assert properties["share"]["x-jay-percent"] is True
    assert properties["share"]["x-jay-places"] == 1
    assert properties["first"]["x-jay-worked"] is True
    assert properties["first"]["type"] == "object"
    assert properties["more"]["anyOf"][0]["x-jay-worked"] is True
    assert properties["words"]["x-jay-worked"] is True
    assert properties["day"]["x-jay-worked"] is True
    assert properties["day"]["format"] == "date"
    plan = made(total=Decimal("1.5"), share=Decimal(2), first=stop(hours=Decimal(3)))
    back = planner._output.load(planner._output.dump(plan))
    assert back == plan and isinstance(back.total, Decimal)


def test_an_output_schemas_error_names_the_field() -> None:
    @dataclass
    class Inner:
        when: set[int]

    @dataclass
    class Outer:
        inner: list[Inner]

    with pytest.raises(JayError, match="inner: when: "):
        made_agent(Outer)


@pytest.mark.parametrize("mark", [Percent, Places])
def test_a_mark_written_without_its_call(mark: Any) -> None:
    made: Any = dataclass(type("Out", (), {"__annotations__": {"share": Annotated[Decimal, mark]}}))
    with pytest.raises(JayError, match=r"share: .*Percent\(\)") as error:
        made_agent(made)
    assert error.value.code == "shape_refused"


@pytest.mark.parametrize("mark", [Percent, Places])
def test_a_mark_without_its_call_in_a_pydantic_class(mark: Any) -> None:
    pydantic = importlib.import_module("pydantic")
    made = pydantic.create_model("Out", share=(Annotated[Decimal, mark], ...))
    with pytest.raises(JayError, match=r"Percent\(\)") as error:
        made_agent(made)
    assert error.value.code == "shape_refused"


@dataclass
class Marked:
    total: Worked[Decimal]


@pytest.mark.parametrize(
    "annotation",
    [
        Worked[str],
        Annotated[Decimal, Percent()] | None,
        list[Annotated[Decimal, Places(2)]],
        Marked,
    ],
    ids=["worked", "percent", "places", "inside a class"],
)
def test_a_tools_declaration_leaves_the_marks_out(annotation: Any) -> None:
    def one(line: str) -> str:
        """One."""
        return line

    one.__annotations__ = {"line": annotation, "return": annotation}
    definition = tool(effect="read", returns=())(one).definition()
    said = str((definition["input_schema"], definition["output_schema"]))
    assert "x-jay" not in said and "properties" in said


class Odd:
    """A class that says a schema of its own with a field that has no shape."""

    @classmethod
    def model_json_schema(cls, mode: str, by_alias: bool = True) -> dict[str, Any]:
        return {"type": "object", "properties": {"when": {}}, "required": ["when"]}


def test_a_classs_own_schema_names_the_field_too() -> None:
    with pytest.raises(JayError, match="when: an empty shape"):
        made_agent(Odd)
