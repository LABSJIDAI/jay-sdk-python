import asyncio
import copy
import importlib
import re
from collections.abc import Callable
from dataclasses import InitVar, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from types import GenericAlias
from typing import Annotated, Any, ClassVar, Literal, TypedDict

import pytest

from jay_sdk import JayError, Rows, Tool, ToolContext, ToolError, tool


class Colour(Enum):
    RED = "red"
    BLUE = "blue"


@dataclass
class Point:
    x: int
    y: int = 0


class _Numbered(TypedDict):
    number: str


class Order(_Numbered, total=False):
    note: str


@dataclass
class Node:
    next: "Node | None"


# what a type checker would not let a test write
UNTYPED: Any = None
ONE_AS_TEXT: Any = "1"
ADA: Any = "Ada Secret"
NO_ROWS = Rows()

TEXT = {"type": "string"}
WHOLE = {"type": "integer"}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


# annotation, its shape, what Jay sends, what the function gets
SHAPES: list[tuple[Any, dict[str, Any], Any, Any]] = [
    (str, TEXT, "a", "a"),
    (int, WHOLE, 3, 3),
    (float, {"type": "number"}, 1.5, 1.5),
    (bool, {"type": "boolean"}, True, True),
    (None, {"type": "null"}, None, None),
    (int | None, {"anyOf": [WHOLE, {"type": "null"}]}, None, None),
    (Literal["a", "b"], {"type": "string", "enum": ["a", "b"]}, "b", "b"),
    (Colour, {"type": "string", "enum": ["red", "blue"]}, "blue", Colour.BLUE),
    (list[int], {"type": "array", "items": WHOLE}, [1, 2], [1, 2]),
    (dict[str, int], {"type": "object", "additionalProperties": WHOLE}, {"a": 1}, {"a": 1}),
    (Point, _object({"x": WHOLE, "y": WHOLE}, ["x"]), {"x": 1, "y": 2}, Point(1, 2)),
    (Order, _object({"number": TEXT, "note": TEXT}, ["number"]), {"number": "7"}, {"number": "7"}),
    (date, {"type": "string", "format": "date"}, "2026-12-25", date(2026, 12, 25)),
    (
        datetime,
        {"type": "string", "format": "date-time"},
        "2026-12-25T10:00:00+00:00",
        datetime(2026, 12, 25, 10, tzinfo=timezone.utc),
    ),
    (Decimal, {"type": "string", "format": "decimal"}, "10.10", Decimal("10.10")),
    (Annotated[str, "words"], {"type": "string", "description": "words"}, "a", "a"),
]


def _of(annotation: Any, gives: Any = None, body: Callable[[Any], Any] | None = None) -> Any:
    """A tool `echo(x: annotation)` that returns what it got, or what `body` makes of it."""

    def echo(x: object) -> object:
        return x if body is None else body(x)

    echo.__annotations__ = {"x": annotation, "return": annotation if gives is None else gives}
    echo.__doc__ = "Echo."
    return tool(effect="read", returns=())(echo)


@pytest.mark.parametrize("annotation, schema, sent, got", SHAPES, ids=[str(s[0]) for s in SHAPES])
def test_a_type_becomes_its_shape_and_a_value_comes_back_as_that_type(
    annotation: Any, schema: dict[str, Any], sent: Any, got: Any
) -> None:
    seen: list[Any] = []

    def body(x: Any) -> Any:
        seen.append(x)
        return x

    made = _of(annotation, body=body)
    definition = made.definition()
    assert definition["input_schema"] == _object({"x": schema}, ["x"])
    assert definition["output_schema"] == schema
    assert made.call({"x": sent}, {}) == sent
    assert seen == [got] and type(seen[0]) is type(got)


def _returns(gives: Any, value: Any) -> Any:
    """A tool that declares `gives` and returns `value`."""
    return _of(str, gives, lambda _: value)


def test_a_time_with_z_is_taken() -> None:
    assert _of(datetime).call({"x": "2026-12-25T10:00:00Z"}, {}) == "2026-12-25T10:00:00+00:00"


@pytest.mark.parametrize(
    "annotation, sent",
    [
        (str, 3),
        (int, True),
        (int, 1.5),
        (float, "1.5"),
        (float, float("nan")),
        (bool, 1),
        (Literal["a"], "b"),
        (Literal[1], True),
        (Colour, "green"),
        (list[int], ["1"]),
        (dict[str, int], {"a": "1"}),
        (Point, {"x": 1, "z": 2}),
        (Point, {"y": 1}),
        (Order, {}),
        (date, "yesterday"),
        (Decimal, 10.1),
        (Decimal, "NaN"),
        (Decimal, "ten"),
    ],
)
def test_a_wrong_argument_names_its_field_and_the_function_is_not_run(
    annotation: Any, sent: Any
) -> None:
    ran: list[Any] = []
    with pytest.raises(ToolError, match="x"):
        _of(annotation, body=ran.append).call({"x": sent}, {})
    assert ran == []


@pytest.mark.parametrize("arguments", [{}, {"x": "a", "other": 1}, ["a"]])
def test_an_argument_left_out_or_unknown_is_refused(arguments: Any) -> None:
    with pytest.raises(ToolError):
        _of(str).call(arguments, {})


def test_a_field_marked_not_required_is_not_required() -> None:
    # typing_extensions' marks, which a company on 3.10 uses (mypy brings the package here)
    marks = importlib.import_module("typing_extensions")
    fields = {"number": str, "note": marks.NotRequired[str]}
    order = marks.TypedDict("Marked", fields)
    said = _of(order).definition()["input_schema"]["properties"]["x"]
    assert said == _object({"number": TEXT, "note": TEXT}, ["number"])


def test_an_argument_left_out_has_the_functions_own_default() -> None:
    @tool(effect="read", returns=())
    def later(day: date = date(2026, 1, 2)) -> date:
        """A day."""
        return day

    assert later.definition()["input_schema"]["properties"]["day"]["default"] == "2026-01-02"
    assert later.call({}, {}) == "2026-01-02"


def test_the_same_function_gives_the_same_definition_on_3_10_and_3_15() -> None:
    # 3.10's get_type_hints wraps a parameter with a None default in another Optional.
    @tool(effect="read", returns=())
    def find(name: 'Annotated[str, "Whose"] | None' = None) -> "list[Point]":
        """Find."""
        return []

    assert find.definition()["input_schema"] == _object(
        {
            "name": {
                "anyOf": [{"type": "string", "description": "Whose"}, {"type": "null"}],
                "default": None,
            }
        },
        [],
    )


def _star(*x: str) -> str:
    return ""


def _stars(**x: str) -> str:
    return ""


def _bare(x: str) -> str:
    return ""


def _unknown(x: complex) -> str:
    return ""


def _quoted(x: str) -> str:
    return ""


def _no_result(x: str) -> str:
    return ""


def _any_list(x: str) -> str:
    return ""


def _two_types(x: int | str) -> str:
    return ""


def _itself(x: Node) -> str:
    return ""


def _mixed(x: Literal["a", 1]) -> str:
    return ""


def _number_keys(x: dict[int, str]) -> str:
    return ""


def _none_by_default(x: str = UNTYPED) -> str:
    return ""


def _rows_by_default(x: Rows = NO_ROWS) -> str:
    return ""


def _maybe_context(x: ToolContext | None) -> str:
    return ""


del _bare.__annotations__["x"]
del _no_result.__annotations__["return"]
_quoted.__annotations__["x"] = "Nowhere"
_any_list.__annotations__["x"] = list


@pytest.mark.parametrize(
    "function",
    [
        _star,
        _stars,
        _bare,
        _unknown,
        _quoted,
        _no_result,
        _any_list,
        _two_types,
        _itself,
        _mixed,
        _number_keys,
        _none_by_default,
        _rows_by_default,
        _maybe_context,
    ],
)
def test_what_cannot_be_said_in_a_shape_fails_at_import_and_names_the_parameter(
    function: Callable[..., Any],
) -> None:
    function.__doc__ = "Words."
    named = "return" if function is _no_result else "x"
    with pytest.raises(JayError, match=rf"\b{named}\b") as error:
        tool(effect="read", returns=(), name="bad")(function)
    assert error.value.code == "shape_refused"


@pytest.mark.parametrize("said, word", [({"returns": ()}, 'effect="read"'), ({}, "effect")])
def test_effect_and_returns_must_be_said(said: dict[str, Any], word: str) -> None:
    def f() -> str:
        """Words."""
        return ""

    with pytest.raises(JayError, match=word):
        tool(**said)(f)
    with pytest.raises(JayError, match=r"returns=\(\)"):
        tool(effect="read")(f)


@pytest.mark.parametrize(
    "said, code",
    [({"at_once": 0}, "too_large"), ({"at_once": 5}, "too_large"), ({"seconds": 0}, "too_large")],
)
def test_a_number_out_of_range_fails_at_import(said: dict[str, Any], code: str) -> None:
    def f() -> str:
        """Words."""
        return ""

    with pytest.raises(JayError) as error:
        tool(effect="read", returns=(), **said)(f)
    assert error.value.code == code


def test_a_shape_over_4_kb_fails_at_import() -> None:
    with pytest.raises(JayError) as error:
        _of(Annotated[str, "w" * 4096])
    assert error.value.code == "too_large"


def test_money_goes_as_text_and_never_as_a_float() -> None:
    assert _of(str, Decimal, lambda _: Decimal("10.10")).call({"x": ""}, {}) == "10.10"
    assert _of(str, Decimal, lambda _: Decimal("1E+3")).call({"x": ""}, {}) == "1000"
    wrong: list[tuple[type, Any]] = [
        (Decimal, 10.1),
        (Decimal, 10),
        (Decimal, Decimal("NaN")),
        (Decimal, Decimal("Infinity")),
        (float, float("nan")),
        (float, float("inf")),
    ]
    for gives, value in wrong:
        with pytest.raises(TypeError):
            _returns(gives, value).call({"x": ""}, {})


@pytest.mark.parametrize(
    "gives, value",
    [
        (str, None),
        (int, "3"),
        (date, datetime(2026, 1, 1)),
        (Point, {"x": 1, "y": 2}),
        (Point, Point(x=ONE_AS_TEXT)),
        (Order, {"number": "7", "secret": "s"}),
        (list[int], (1,)),
    ],
)
def test_a_result_of_another_type_than_declared_is_a_failure_and_not_a_result(
    gives: Any, value: Any
) -> None:
    with pytest.raises(TypeError, match="result"):
        _returns(gives, value).call({"x": ""}, {})


def test_an_empty_list_and_none_are_results() -> None:
    assert _of(str, list[int], lambda _: []).call({"x": ""}, {}) == []
    assert _of(str, int | None, lambda _: None).call({"x": ""}, {}) is None


def test_a_result_over_64_kb_is_a_failure_that_says_to_return_a_page() -> None:
    assert _of(int, str, lambda n: "a" * n).call({"x": 65534}, {})  # with its quotes: 64 KB
    with pytest.raises(ToolError, match="page"):
        _of(int, str, lambda n: "a" * n).call({"x": 65535}, {})


def test_rows_come_beside_the_arguments() -> None:
    @tool(effect="read", returns=())
    def total(orders: Rows) -> int:
        """Add."""
        assert type(orders) is Rows
        return sum(row["n"] for row in orders)

    assert total.call({}, {"orders": [{"n": 1}, {"n": 2}]}) == 3
    refused: tuple[dict[str, Any], ...] = ({}, {"orders": [1]}, {"orders": [], "more": []})
    for wrong in refused:
        with pytest.raises(ToolError, match="rows"):
            total.call({}, wrong)


def test_the_context_is_no_part_of_the_shape_and_reaches_the_function() -> None:
    @tool(effect="read", returns=())
    def who(context: ToolContext) -> str:
        """Who asks."""
        return context.person

    assert who.definition()["input_schema"] == _object({}, [])
    assert who.call({}, {}, ToolContext("c", None, "test", "p-1")) == "p-1"
    with pytest.raises(ToolError):
        who.call({"context": {}}, {}, ToolContext("c", None, "test", "p-1"))


def test_an_async_function_is_taken() -> None:
    @tool(effect="read", returns=())
    async def later(x: int) -> int:
        """Later."""
        await asyncio.sleep(0)
        return x

    assert later.call({"x": 4}, {}) == 4


def test_the_function_still_works_as_it_did() -> None:
    @tool(effect="read", returns=(), name="other_name")
    def double(x: int) -> int:
        """Twice."""
        return 2 * x

    assert isinstance(double, Tool) and double.name == "other_name"
    assert double(x=2) == 4


def test_a_definition_changed_by_its_reader_stays_as_it_was() -> None:
    made = _of(str)
    made.definition()["input_schema"]["properties"].clear()
    assert made.definition()["input_schema"]["properties"] == {"x": TEXT}


def test_a_tools_words_are_cut_at_500_characters() -> None:
    assert ToolError("a" * 501).words == "a" * 500


@dataclass
class _Holds:
    items: list[int] = field(default_factory=list)


def test_a_field_with_a_default_factory_is_not_required() -> None:
    assert _of(_Holds).definition()["input_schema"]["properties"]["x"]["required"] == []


class _Model:
    """What a class of Pydantic's offers, without Pydantic."""

    @classmethod
    def model_json_schema(cls, mode: str, by_alias: bool = True) -> dict[str, Any]:
        stop = {"title": "Stop", "type": "object", "properties": {"title": {"title": "T", **TEXT}}}
        return {
            "title": "Plan",
            "type": "object",
            "properties": {"stops": {"type": "array", "items": {"$ref": "#/$defs/Stop"}}},
            "required": ["stops"],
            "$defs": {"Stop": stop},
        }

    @classmethod
    def model_validate(cls, value: Any) -> "_Model":
        return cls()

    def model_dump(self, **how: Any) -> dict[str, Any]:
        return {"stops": []}


def test_a_class_that_offers_a_schema_is_said_without_references_or_titles() -> None:
    made = _of(_Model)
    stop = {"type": "object", "properties": {"title": TEXT}, "additionalProperties": False}
    assert made.definition()["output_schema"] == {
        "type": "object",
        "properties": {"stops": {"type": "array", "items": stop}},
        "required": ["stops"],
        "additionalProperties": False,
    }
    assert made.call({"x": {"stops": []}}, {}) == {"stops": []}


def test_a_model_of_pydantic_works_when_the_company_has_pydantic() -> None:
    pydantic = importlib.import_module("pydantic")
    stop = pydantic.create_model("Stop", line=(str, ...))
    plan = pydantic.create_model("Plan", stops=(GenericAlias(list, stop), ...), hours=(float, ...))
    made = _of(plan)
    said = made.definition()["input_schema"]["properties"]["x"]
    assert said["properties"]["stops"]["items"]["properties"] == {"line": TEXT}
    assert "$defs" not in str(made.definition()) and "title" not in str(made.definition())
    sent = {"stops": [{"line": "3"}], "hours": 2.0}
    assert made.call({"x": sent}, {}) == sent
    with pytest.raises(ToolError, match=r"x\.stops\.0\.line"):
        made.call({"x": {"stops": [{}], "hours": 1}}, {})
    money = pydantic.create_model("Money", total=(Decimal, ...), n=(int, 0))
    paid = _of(money, str, lambda got: str(got.total))
    told = paid.definition()["input_schema"]["properties"]["x"]["properties"]["total"]
    assert told == MONEY
    assert paid.call({"x": {"total": "10.10"}}, {}) == "10.10"
    for wrong in ({"total": 10.1}, {"total": "1", "n": "1"}, {"total": "1", "more": 1}):
        with pytest.raises(ToolError, match=r"x\."):
            paid.call({"x": wrong}, {})
    mixed = pydantic.create_model("Mixed", a=(Decimal | int, ...), b=(float | str, ...))
    both = _of(mixed)
    told = both.definition()["output_schema"]["properties"]
    assert told == {"a": {"anyOf": [MONEY, WHOLE]}, "b": {"anyOf": [NUMBER, TEXT]}}
    out = both.call({"x": {"a": "1.5", "b": 1.5}}, {})
    assert out == {"a": "1.5", "b": 1.5}
    for bad in (1.5, "1E+999999999"):
        with pytest.raises(ToolError, match=r"x\.a: "):
            both.call({"x": {"a": bad, "b": "t"}}, {})
    # pydantic alone would say null for a figure that is none
    nan = plan(stops=[], hours=float("nan"))
    with pytest.raises(TypeError):
        _of(str, plan, lambda _: nan).call({"x": ""}, {})


def _class(
    schema: dict[str, Any],
    dumps: Any = None,
    out: dict[str, Any] | None = None,
    named: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> Any:
    """A stand-in for a class of Pydantic's with this shape; `.seen` is what it validated."""

    class Stand:
        seen: ClassVar[list[Any]] = []

        @classmethod
        def model_json_schema(cls, mode: str, by_alias: bool = True) -> dict[str, Any]:
            # Pydantic answers each mode by itself; `out` where the two differ, and `named`
            # (by the fields' own names, coming in and going out) where there are aliases
            coming, going = (schema, out or schema) if by_alias or named is None else named
            return copy.deepcopy(going if mode == "serialization" else coming)

        @classmethod
        def model_validate(cls, value: Any) -> "Stand":
            cls.seen.append(value)
            return cls()

        def model_dump(self, **how: Any) -> Any:
            return dumps

    return Stand


def _said(schema: dict[str, Any]) -> dict[str, Any]:
    """What Jay is told of a class with this shape."""
    said: dict[str, Any] = _of(_class(schema)).definition()["input_schema"]["properties"]["x"]
    return said


def _one(field: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": {"n": field}, "required": ["n"]}


NUMBER = {"type": "number"}
MONEY = {"type": "string", "format": "decimal"}
NULL = {"type": "null"}


@pytest.mark.parametrize(
    "field, told",
    [
        (
            {
                **WHOLE,
                "minimum": 0,
                "maximum": 9,
                "exclusiveMinimum": 0,
                "exclusiveMaximum": 9,
                "multipleOf": 1,
                "title": "N",
                "examples": [1],
                "deprecated": True,
                "readOnly": True,
                "writeOnly": True,
            },
            WHOLE,
        ),
        ({**TEXT, "minLength": 1, "maxLength": 2, "pattern": "^a", "format": "uuid"}, TEXT),
        (
            {"type": "array", "items": WHOLE, "minItems": 1, "maxItems": 2, "uniqueItems": True},
            {"type": "array", "items": WHOLE},
        ),
        ({**TEXT, "const": "a"}, {**TEXT, "enum": ["a"]}),
        ({**TEXT, "format": "date"}, {**TEXT, "format": "date"}),
        ({**TEXT, "format": "date-time"}, {**TEXT, "format": "date-time"}),
        (
            {"type": "object", "additionalProperties": WHOLE},
            {"type": "object", "additionalProperties": WHOLE},
        ),
    ],
)
def test_a_classs_shape_is_brought_to_jays_words(
    field: dict[str, Any], told: dict[str, Any]
) -> None:
    said = _said(_one(field))
    assert said == {**_one(told), "additionalProperties": False}


@pytest.mark.parametrize(
    "field, word",
    [
        ({"oneOf": [TEXT]}, "oneOf"),
        ({"oneOf": [TEXT], "discriminator": {}}, "oneOf|discriminator"),
        ({**TEXT, "discriminator": {}}, "discriminator"),
        ({"allOf": [TEXT]}, "allOf"),
        ({**TEXT, "not": TEXT}, "not"),
        ({**TEXT, "if": TEXT}, "if"),
        ({"type": "array", "prefixItems": [TEXT]}, "prefixItems"),
        ({"type": "object", "patternProperties": {}}, "patternProperties"),
        ({"type": "object", "additionalProperties": True}, "additionalProperties"),
        ({"type": "object", "propertyNames": TEXT}, "propertyNames"),
        ({"type": "array", "items": {}}, "empty"),
        ({}, "empty"),
        ({"title": "Anything", "default": 1}, "empty"),
        ({"type": "object", "additionalProperties": {}}, "empty"),
    ],
)
def test_a_classs_shape_that_jay_cannot_take_fails_at_import(
    field: dict[str, Any], word: str
) -> None:
    with pytest.raises(JayError, match=rf"parameter x: .*({word})") as error:
        _of(_class(_one(field)), str, lambda _: "")
    assert error.value.code == "shape_refused"


DECIMAL_IN = {"anyOf": [NUMBER, TEXT]}
ORDER: dict[str, Any] = {
    "type": "object",
    "properties": {
        "n": WHOLE,
        "money": DECIMAL_IN,
        "ratio": NUMBER,
        "days": {"type": "array", "items": {**TEXT, "format": "date"}},
        "note": {"anyOf": [TEXT, NULL]},
    },
    "required": ["n", "money", "ratio", "days"],
}
ORDER_OUT = {**ORDER, "properties": {**ORDER["properties"], "money": TEXT}}
GOOD_ORDER = {"n": 1, "money": "10.10", "ratio": 2, "days": ["2026-01-31"], "note": None}


@pytest.mark.parametrize(
    "changed, place",
    [
        ({"n": "1"}, "x.n"),
        ({"n": True}, "x.n"),
        ({"money": 10.1}, "x.money"),
        ({"money": "NaN"}, "x.money"),
        ({"money": "1E+999999999"}, "x.money"),
        ({"ratio": float("inf")}, "x.ratio"),
        ({"ratio": float("nan")}, "x.ratio"),
        ({"ratio": 10**400}, "x.ratio"),
        ({"days": ["20260131"]}, "x.days.0"),
        ({"note": 3}, "x.note"),
        ({"other": 1}, "x.other"),
    ],
)
def test_a_classs_argument_is_held_to_its_shape_before_the_class_sees_it(
    changed: dict[str, Any], place: str
) -> None:
    model = _class(ORDER, out=ORDER_OUT)
    made = _of(model, str, lambda _: "")
    with pytest.raises(ToolError, match=rf"arguments: {re.escape(place)}: "):
        made.call({"x": {**GOOD_ORDER, **changed}}, {})
    assert model.seen == []
    made.call({"x": GOOD_ORDER}, {})
    assert model.seen == [GOOD_ORDER]


def test_a_classs_field_left_out_is_named() -> None:
    with pytest.raises(ToolError, match=r"x\.n: it is missing"):
        _of(_class(ORDER, out=ORDER_OUT), str, lambda _: "").call({"x": {}}, {})


@pytest.mark.parametrize(
    "annotation, sent",
    [
        (float, 10**400),
        (Decimal, "1E+999999999"),
        (Decimal, "1E-999999999"),
        (Decimal, "0E+999999999"),
        (Decimal, "1E+101"),
        (str, "\ud800"),
        (dict[str, int], {"\ud800": 1}),
        (date, "20260131"),
        (date, "2026-W01-1"),
        (datetime, "20260131T100000"),
        (datetime, "2026-01-31"),
    ],
)
def test_a_value_that_cannot_be_held_is_the_models_to_mend(annotation: Any, sent: Any) -> None:
    with pytest.raises(ToolError, match=r"arguments: x\b"):
        _of(annotation).call({"x": sent}, {})


def test_a_decimal_up_to_100_places_is_taken() -> None:
    assert _of(Decimal).call({"x": "1E+100"}, {}) == "1" + "0" * 100


@pytest.mark.parametrize(
    "sent, got",
    [
        ("2026-01-31T10:00:00.5Z", "2026-01-31T10:00:00.500000+00:00"),
        ("2026-01-31T10:00:00.1234567+03:00", "2026-01-31T10:00:00.123456+03:00"),
        ("2026-01-31 10:00", "2026-01-31T10:00:00"),
    ],
)
def test_a_time_is_read_the_same_on_every_python(sent: str, got: str) -> None:
    assert _of(datetime).call({"x": sent}, {}) == got


@pytest.mark.parametrize(
    "gives, value",
    [
        (float, 10**400),
        (Decimal, Decimal("1E+999999999")),
        (str, "\ud800"),
        (_class({"type": "object", "properties": {}}, {"a": Decimal("1E+101")}), None),
        (_class({"type": "object", "properties": {}}, {"a": ["\ud800"]}), None),
        (_class({"type": "object", "properties": {}}, {"\ud800": 1}), None),
    ],
)
def test_a_result_that_cannot_be_written_is_a_failure_by_its_name(gives: Any, value: Any) -> None:
    if value is None:
        value = gives()
    with pytest.raises(TypeError, match=r"declare: result\b"):
        _returns(gives, value).call({"x": ""}, {})


@pytest.mark.parametrize(
    "gives, value, place",
    [
        (dict[str, int], {"Ada Secret": "x"}, "result.*"),
        (dict[str, str], {"Ada Secret": 1}, "result.*"),
        (Order, {"number": "7", "Ada Secret": "x"}, "result"),
        (list[Point], [Point(1, ADA)], "result.0.y"),
    ],
)
def test_the_failure_names_the_place_and_nothing_of_the_result(
    gives: Any, value: Any, place: str
) -> None:
    with pytest.raises(TypeError) as error:
        _returns(gives, value).call({"x": ""}, {})
    assert f": {place}: " in str(error.value)
    assert "Secret" not in str(error.value)


@pytest.mark.parametrize("key", ["seconds", "at_once"])
@pytest.mark.parametrize("wrong", [1.5, True, "2", None])
def test_seconds_and_at_once_are_whole_numbers(key: str, wrong: Any) -> None:
    def f() -> str:
        """Words."""
        return ""

    said: dict[str, Any] = {key: wrong}
    with pytest.raises(JayError, match=key):
        tool(effect="read", returns=(), **said)(f)


def test_a_name_of_39_characters_is_refused() -> None:
    def f() -> str:
        """Words."""
        return ""

    assert tool(effect="read", returns=(), name="a" * 38)(f).name == "a" * 38
    with pytest.raises(JayError) as error:
        tool(effect="read", returns=(), name="a" * 39)(f)
    assert error.value.code == "name_refused"


def test_the_first_paragraph_ends_at_a_line_of_spaces() -> None:
    def f() -> str:
        return ""

    f.__doc__ = "One.\n  \t\nTwo."
    assert tool(effect="read", returns=())(f).definition()["description"] == "One."


@dataclass
class _Init:
    x: int
    extra: InitVar[int] = 0


@dataclass
class _Own:
    x: int

    def __init__(self, x: int) -> None:
        self.x = x


@pytest.mark.parametrize("cls", [_Init, _Own])
def test_a_dataclass_that_is_not_built_from_its_fields_fails_at_import(cls: type) -> None:
    with pytest.raises(JayError, match=cls.__name__) as error:
        _of(cls)
    assert error.value.code == "shape_refused"


def test_a_tool_carries_its_functions_name_and_words() -> None:
    def double(x: int) -> int:
        """Twice."""
        return 2 * x

    made: Any = tool(effect="read", returns=(), name="other")(double)
    assert (made.__name__, made.__doc__, made.__wrapped__) == ("double", "Twice.", double)
    assert made.name == "other"


def _fits(schema: dict[str, Any], value: Any) -> bool:
    """Whether a value is what a declared shape says."""
    if "anyOf" in schema:
        return any(_fits(one, value) for one in schema["anyOf"])
    if "enum" in schema:
        return value in schema["enum"]
    kinds: dict[str, Any] = {
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "null": (type(None),),
        "array": (list,),
        "object": (dict,),
    }
    if not isinstance(value, kinds[schema["type"]]):
        return False
    if schema.get("format") == "decimal":
        return Decimal(value).is_finite()
    if schema["type"] == "array":
        return all(_fits(schema["items"], one) for one in value)
    if schema["type"] == "object":
        parts = schema.get("properties", {})
        rest = schema["additionalProperties"]
        return set(schema.get("required", [])) <= value.keys() and all(
            _fits(parts[k], v) if k in parts else bool(rest) and _fits(rest, v)
            for k, v in value.items()
        )
    return True


INNER_IN = {"type": "object", "properties": {"d": DECIMAL_IN}, "required": ["d"]}
INNER_OUT = {"type": "object", "properties": {"d": TEXT}, "required": ["d"]}
INNER = {
    "type": "object",
    "properties": {"d": MONEY},
    "required": ["d"],
    "additionalProperties": False,
}
REF = {"$ref": "#/$defs/In"}

# A field `n`, as Pydantic 2.14.4 says it in each mode (titles left out); what Jay is told of
# it; what a result holds; what is taken; what is refused, at which place.
FIELDS: dict[str, tuple[Any, Any, Any, list[Any], list[Any], list[tuple[Any, str]]]] = {
    "Decimal": (DECIMAL_IN, TEXT, MONEY, ["1.5"], ["1.5"], [(1.5, "x.n")]),
    "Decimal | int": (
        {"anyOf": [NUMBER, TEXT, WHOLE]},
        {"anyOf": [TEXT, WHOLE]},
        {"anyOf": [MONEY, WHOLE]},
        ["1.5", 2],
        ["1.5", 2],
        [(1.5, "x.n"), ("1E+999999999", "x.n"), ("a", "x.n")],
    ),
    "Decimal | None": (
        {"anyOf": [NUMBER, TEXT, NULL]},
        {"anyOf": [TEXT, NULL]},
        {"anyOf": [MONEY, NULL]},
        ["1.5", None],
        ["1.5", None],
        [(1.5, "x.n"), ("1E+999999999", "x.n")],
    ),
    "float | str": (DECIMAL_IN, DECIMAL_IN, DECIMAL_IN, [1.5, "a"], [1.5, "a"], [(True, "x.n")]),
    "str": (TEXT, TEXT, TEXT, ["a"], ["a"], [(1, "x.n")]),
    "list[Decimal]": (
        {"type": "array", "items": DECIMAL_IN},
        {"type": "array", "items": TEXT},
        {"type": "array", "items": MONEY},
        [["1.5"]],
        [["1.5"]],
        [([1.5], "x.n.0")],
    ),
    "dict[str, Decimal]": (
        {"type": "object", "additionalProperties": DECIMAL_IN},
        {"type": "object", "additionalProperties": TEXT},
        {"type": "object", "additionalProperties": MONEY},
        [{"a": "1.5"}],
        [{"a": "1.5"}],
        [({"a": 1.5}, "x.n.a")],
    ),
    "a model": (REF, REF, INNER, [{"d": "1.5"}], [{"d": "1.5"}], [({"d": 1.5}, "x.n.d")]),
    "a model | None": (
        {"anyOf": [REF, NULL]},
        {"anyOf": [REF, NULL]},
        {"anyOf": [INNER, NULL]},
        [{"d": "1.5"}, None],
        [{"d": "1.5"}, None],
        [({"d": 1.5}, "x.n.d")],
    ),
}


@pytest.mark.parametrize("name", FIELDS)
def test_money_in_a_class_is_told_by_both_of_its_schemas(name: str) -> None:
    takes, gives, told, dumped, taken, refused = FIELDS[name]
    shape = {**_one(told), "additionalProperties": False}
    for value in dumped:
        model = _class(
            {**_one(takes), "$defs": {"In": INNER_IN}},
            {"n": value},
            {**_one(gives), "$defs": {"In": INNER_OUT}},
        )
        made = _of(model)
        assert made.definition()["input_schema"]["properties"]["x"] == shape
        assert made.definition()["output_schema"] == shape
        out = _returns(model, model()).call({"x": ""}, {})
        assert _fits(shape, out), out
    for sent in taken:
        made.call({"x": {"n": sent}}, {})
    for sent, place in refused:
        with pytest.raises(ToolError, match=rf"arguments: {re.escape(place)}: "):
            made.call({"x": {"n": sent}}, {})
    assert model.seen == [{"n": sent} for sent in taken]


def test_a_decimals_default_and_words_stay() -> None:
    takes = {"anyOf": [{**NUMBER, "minimum": 0}, {**TEXT, "pattern": "x"}], "default": "1"}
    model = _class(_one({**takes, "description": "d"}), out=_one({**TEXT, "description": "d"}))
    said = _of(model).definition()["input_schema"]["properties"]["x"]["properties"]["n"]
    assert said == {**MONEY, "default": "1", "description": "d"}


def _object_of(**properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties)}


def _closed(**properties: dict[str, Any]) -> dict[str, Any]:
    return {**_object_of(**properties), "additionalProperties": False}


# A place that one of the two schemas alone has, as Pydantic 2.14.4 says it: the two answers,
# what is told of the result, and a result.
ALONE = {
    "a computed text": (_object_of(), _object_of(label=TEXT), _closed(label=TEXT), {"label": "x"}),
    "a computed Decimal": (
        _object_of(),
        _object_of(total=TEXT),
        _closed(total=TEXT),
        {"total": "1.5"},
    ),
}


@pytest.mark.parametrize("name", ALONE)
def test_a_result_is_told_as_it_is_sent_where_the_other_schema_has_no_such_place(
    name: str,
) -> None:
    takes, gives, told, value = ALONE[name]
    model = _class(takes, value, gives)
    made = _returns(model, model())
    said = made.definition()["output_schema"]
    assert said == told
    out = made.call({"x": ""}, {})
    assert _fits(said, out), out


def test_a_field_is_paired_by_its_own_name_whatever_it_is_sent_as() -> None:
    def lines(all_of_them: str, price: str, field: dict[str, Any]) -> dict[str, Any]:
        items = {"type": "array", "items": {"$ref": "#/$defs/Line"}}
        return {
            **_object_of(**{all_of_them: items}),
            "$defs": {"Line": _object_of(**{price: field})},
        }

    model = _class(
        lines("Lines", "Price", DECIMAL_IN),
        {"Sent": [{"price": "1.5"}]},
        lines("Sent", "price", TEXT),
        named=(lines("lines", "price", DECIMAL_IN), lines("lines", "price", TEXT)),
    )
    made = _returns(model, model())
    definition = made.definition()
    assert definition["input_schema"]["properties"]["x"] == {"type": "string"}
    assert definition["output_schema"] == _closed(
        Sent={"type": "array", "items": _closed(price=MONEY)}
    )
    taken = _of(model, str, lambda _: "")
    said = taken.definition()["input_schema"]["properties"]["x"]
    assert said == _closed(Lines={"type": "array", "items": _closed(Price=MONEY)})
    with pytest.raises(ToolError, match=r"x\.Lines\.0\.Price: "):
        taken.call({"x": {"Lines": [{"Price": 12345678901234567.89}]}}, {})
    sent = {"Lines": [{"Price": "12345678901234567.89"}]}
    taken.call({"x": sent}, {})
    assert model.seen == [sent]


@pytest.mark.parametrize("sent", [1e300, 10**300, -(10**400), "1E+999999999"])
def test_a_number_or_text_that_may_be_a_decimal_is_bounded_as_one(sent: Any) -> None:
    # nothing says beside it whether it is money: a serializer makes a whole number of it
    model = _class(_one(DECIMAL_IN), out=_one(WHOLE))
    made = _of(model, str, lambda _: "")
    said = made.definition()["input_schema"]["properties"]["x"]
    assert said["properties"]["n"] == DECIMAL_IN
    with pytest.raises(ToolError, match=r"x\.n: "):
        made.call({"x": {"n": sent}}, {})
    for usual in (10.1, 3, "1.5", "lot"):
        made.call({"x": {"n": usual}}, {})
    assert model.seen == [{"n": 10.1}, {"n": 3}, {"n": "1.5"}, {"n": "lot"}]


@pytest.mark.parametrize("sent", ["1E+200", 1e300])
def test_a_float_or_a_text_is_not_bounded_as_money(sent: Any) -> None:
    model = _class(_one(DECIMAL_IN))
    _of(model, str, lambda _: "").call({"x": {"n": sent}}, {})
    assert model.seen == [{"n": sent}]


@pytest.mark.parametrize(
    "takes, gives, told",
    [
        # `Annotated[str, Field(max_length=9)] | Decimal`
        (
            {"anyOf": [{**TEXT, "maxLength": 9}, NUMBER, TEXT]},
            {"anyOf": [{**TEXT, "maxLength": 9}, TEXT]},
            MONEY,
        ),
        ({"anyOf": [TEXT, {**TEXT, "minLength": 1}]}, None, TEXT),
        ({"anyOf": [TEXT, {**TEXT, "maxLength": 1}, NULL]}, None, {"anyOf": [TEXT, NULL]}),
    ],
)
def test_equal_members_are_said_once(
    takes: dict[str, Any], gives: dict[str, Any] | None, told: dict[str, Any]
) -> None:
    model = _class(_one(takes), out=None if gives is None else _one(gives))
    said = _of(model, str, lambda _: "").definition()["input_schema"]["properties"]["x"]
    assert said["properties"]["n"] == told


@pytest.mark.parametrize("sent", ["2026-01-31T24:00", "2026-01-31T24:00:00Z"])
def test_hour_24_is_refused_on_every_python(sent: str) -> None:
    with pytest.raises(ToolError, match="x"):
        _of(datetime).call({"x": sent}, {})


def test_pydantics_computed_and_aliased_fields_are_told_as_they_are_sent() -> None:
    pydantic = importlib.import_module("pydantic")

    def label(self: Any) -> str:
        return "x"

    def total(self: Any) -> Decimal:
        return Decimal("1.5")

    computed = type(
        "Computed",
        (pydantic.BaseModel,),
        {
            made.__name__: pydantic.computed_field(property(made), return_type=gives)
            for made, gives in ((label, str), (total, Decimal))
        },
    )
    sent_as = pydantic.create_model(
        "SentAs", paid=(Decimal, pydantic.Field(serialization_alias="Paid"))
    )
    taken_as = pydantic.create_model(
        "TakenAs", paid=(Decimal, pydantic.Field(validation_alias="Paid"))
    )
    cases: list[tuple[Any, Any, dict[str, Any]]] = [
        (computed, computed(), {"label": TEXT, "total": TEXT}),
        (sent_as, sent_as(paid="1.5"), {"Paid": MONEY}),
        (taken_as, taken_as(Paid="1.5"), {"paid": MONEY}),
    ]
    for model, value, told in cases:
        made = _returns(model, value)
        said = made.definition()["output_schema"]
        assert said["properties"] == told
        out = made.call({"x": ""}, {})
        assert _fits(said, out), out

    line = pydantic.create_model("Line", price=(Decimal, pydantic.Field(validation_alias="Price")))
    order = pydantic.create_model(
        "Order",
        lines=(GenericAlias(list, line), pydantic.Field(validation_alias="Lines")),
    )
    priced = _of(order, str, lambda got: str(got.lines[0].price))
    said = priced.definition()["input_schema"]["properties"]["x"]["properties"]["Lines"]
    assert said["items"]["properties"] == {"Price": MONEY}
    cents = "12345678901234567.89"
    assert priced.call({"x": {"Lines": [{"Price": cents}]}}, {}) == cents
    with pytest.raises(ToolError, match=r"x\.Lines\.0\.Price: "):
        priced.call({"x": {"Lines": [{"Price": 1.5}]}}, {})

    def whole(self: Any, value: Decimal) -> int:
        return int(value)

    counted = type(
        "Counted",
        (pydantic.BaseModel,),
        {
            "__annotations__": {"n": Decimal},
            "whole": pydantic.field_serializer("n")(whole),
        },
    )
    either = pydantic.create_model("Either", lot=(float | str, ...))
    number_or_text = _of(counted, str, lambda got: "")
    for sent in (1e300, 10**300, "1E+999999999"):
        with pytest.raises(ToolError, match=r"x\.n: "):
            number_or_text.call({"x": {"n": sent}}, {})
    assert _of(either, str, lambda got: got.lot).call({"x": {"lot": "1E+200"}}, {}) == "1E+200"

    short = Annotated[str, pydantic.Field(max_length=9)]
    twice = pydantic.create_model("Twice", v=(short | Decimal, ...))
    said = _of(twice).definition()["input_schema"]["properties"]["x"]["properties"]["v"]
    assert said == MONEY


def test_two_fields_sent_under_one_name_are_refused_in_words() -> None:
    model = _class(_object_of(one=TEXT), named=(_object_of(a=TEXT, b=TEXT),) * 2)
    with pytest.raises(JayError, match="two of its fields are sent under one name"):
        _of(model)
