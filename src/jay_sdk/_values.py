"""Shapes and their values: what each takes, both ways, and where a value is wrong."""

from __future__ import annotations

import dataclasses
import json
import math
import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from types import NoneType
from typing import Any, NamedTuple

MAX_EXPONENT = 100  # of a Decimal, either way
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_TIME = re.compile(  # to the minute, the seconds, their fraction, the zone
    r"(\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):\d{2})(?:(:\d{2})(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?",
    re.ASCII,
)


class Wrong(ValueError):
    """A value that is not what its shape says. It names where, and never the value."""

    def __init__(self, wanted: str, path: str = "", came: str = "") -> None:
        # its type alone: a log or an error holds no value
        said = f"{wanted}, {came.rpartition('(')[2][:-1]} came" if came else wanted
        super().__init__(f"{path}: {said}" if path else said)
        # `came` holds the value, "1 (int)": for the lines of a result alone
        self.wanted, self.path, self.came = wanted, path, came


class Shape(NamedTuple):
    schema: dict[str, Any]
    load: Callable[[Any], Any]  # from what Jay sends to what the function gets
    dump: Callable[[Any], Any]  # from what the function returns to what Jay gets


def at(key: object, convert: Callable[[Any], Any], value: Any) -> Any:
    try:
        return convert(value)
    except Wrong as wrong:
        path = f"{key}.{wrong.path}" if wrong.path else str(key)
        raise Wrong(wrong.wanted, path, wrong.came) from None


def _came(value: Any) -> str:
    return f"{value!r:.40} ({type(value).__name__})"


def fits(holds: bool, wanted: str, value: Any) -> None:
    """`need`, of a value's own type: the refusal says what came."""
    if not holds:
        raise Wrong(f"{wanted} is wanted", "", _came(value))


def _saying(convert: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """`convert`, whose refusal of the value says what came."""

    def said(value: Any) -> Any:
        try:
            return convert(value)
        except Wrong as wrong:
            if wrong.path or wrong.came:  # a part of it, which has said it
                raise
            raise Wrong(wrong.wanted, "", _came(value)) from None

    return said


def _shape(schema: dict[str, Any], load: Callable[[Any], Any], dump: Callable[[Any], Any]) -> Shape:
    return Shape(schema, _saying(load), _saying(dump))


def need(holds: bool, wanted: str) -> None:
    if not holds:
        raise Wrong(f"{wanted} is wanted")


def _plain(kind: str, types: tuple[type, ...], wanted: str) -> Shape:
    def same(value: Any) -> Any:
        # bool is an int to Python and not to anyone else
        need(isinstance(value, types) and (bool in types or type(value) is not bool), wanted)
        return value

    return _shape({"type": kind}, same, same)


def encodes(text: str) -> bool:
    """Whether it can be written: a lone surrogate cannot."""
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def bounded(number: Decimal) -> bool:
    # written out in full, so an exponent is as many bytes as it says
    return number.is_finite() and abs(number.adjusted()) <= MAX_EXPONENT


def _text(value: Any) -> str:
    need(isinstance(value, str), "a text")
    need(encodes(value), "a text with no lone surrogate")
    return str.__str__(value)


def _number(value: Any) -> float:
    need(isinstance(value, (int, float)) and type(value) is not bool, "a number")
    try:
        number = float(value)
    except OverflowError:
        raise Wrong("a number of a float's size is wanted") from None
    need(math.isfinite(number), "a finite number")
    return number


def _money(value: Any) -> Decimal:
    need(isinstance(value, str), "a decimal number as text")
    try:
        number = Decimal(value)
    except ArithmeticError:
        raise Wrong("a decimal number as text is wanted") from None
    need(bounded(number), f"a finite number, {MAX_EXPONENT} places at most,")
    return number


def _money_as_text(value: Any) -> str:
    need(isinstance(value, Decimal), "a Decimal")
    need(bounded(value), f"a finite Decimal of {MAX_EXPONENT} places at most")
    return f"{value:f}"


def _a_date(value: Any) -> date:
    wanted = 'a date as text, as "2026-01-31",'
    need(isinstance(value, str) and _DATE.fullmatch(value) is not None, wanted)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Wrong(f"{wanted} is wanted") from None


def _date_as_text(value: Any) -> str:
    need(isinstance(value, date) and not isinstance(value, datetime), "a date")
    return str(value.isoformat())


def _a_time(value: Any) -> datetime:
    wanted = 'a date and time as text, as "2026-01-31T10:00:00Z",'
    found = _TIME.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        raise Wrong(f"{wanted} is wanted")
    minute, second, fraction, zone = found.groups()
    # 3.10 reads three or six digits of a second, and no Z
    fraction = fraction[:7].ljust(7, "0") if fraction else ""
    zone = "+00:00" if zone == "Z" else zone or ""
    try:
        return datetime.fromisoformat(f"{minute}{second or ''}{fraction}{zone}")
    except ValueError:
        raise Wrong(f"{wanted} is wanted") from None


def _time_as_text(value: Any) -> str:
    need(isinstance(value, datetime), "a datetime")
    return str(value.isoformat())


SCALARS: dict[Any, Shape] = {
    str: _shape({"type": "string"}, _text, _text),
    int: _plain("integer", (int,), "a whole number"),
    bool: _plain("boolean", (bool,), "true or false"),
    float: _shape({"type": "number"}, _number, _number),
    NoneType: _plain("null", (NoneType,), "null"),
    date: _shape({"type": "string", "format": "date"}, _a_date, _date_as_text),
    datetime: _shape({"type": "string", "format": "date-time"}, _a_time, _time_as_text),
    Decimal: _shape({"type": "string", "format": "decimal"}, _money, _money_as_text),
}
_CHOICES = {str: "string", int: "integer", float: "number", bool: "boolean"}


def choice(values: list[Any], made: list[Any]) -> Shape:
    """One of `values` on the wire, the member of `made` at the same place in the function."""
    kinds = {type(value) for value in values}
    if len(kinds) != 1 or not kinds <= _CHOICES.keys():
        raise TypeError("its choices are not all texts, or all numbers")
    kind = kinds.pop()
    wanted = f"one of {', '.join(map(repr, values))}"

    def load(value: Any) -> Any:
        need(type(value) is kind and value in values, wanted)
        return made[values.index(value)]

    def dump(value: Any) -> Any:
        need(value in made and isinstance(value, bool) == (kind is bool), wanted)
        return values[made.index(value)]

    return _shape({"type": _CHOICES[kind], "enum": values}, load, dump)


def maybe(shape: Shape) -> Shape:
    return Shape(
        {"anyOf": [shape.schema, {"type": "null"}]},
        lambda value: None if value is None else shape.load(value),
        lambda value: None if value is None else shape.dump(value),
    )


def list_of(item: Shape) -> Shape:
    def each(convert: Callable[[Any], Any]) -> Callable[[Any], Any]:
        def every(value: Any) -> list[Any]:
            need(isinstance(value, list), "a list")
            return [at(n, convert, one) for n, one in enumerate(value)]

        return every

    return _shape({"type": "array", "items": item.schema}, each(item.load), each(item.dump))


def map_of(item: Shape) -> Shape:
    def each(convert: Callable[[Any], Any], incoming: bool) -> Callable[[Any], Any]:
        def every(value: Any) -> dict[str, Any]:
            fits(isinstance(value, dict), "an object", value)
            need(all(isinstance(k, str) and encodes(k) for k in value), "text for each name")
            return {key: at(key if incoming else "*", convert, one) for key, one in value.items()}

        return every

    schema = {"type": "object", "additionalProperties": item.schema}
    return Shape(schema, each(item.load, True), each(item.dump, False))


def record(
    parts: dict[str, Shape],
    required: list[str],
    make: Callable[[dict[str, Any]], Any],
    take: Callable[[Any], dict[str, Any]],
) -> Shape:
    """An object with named fields: `make` builds one, `take` gives a built one's fields."""

    def checked(value: Any, incoming: bool) -> dict[str, Any]:
        fits(isinstance(value, dict), "an object", value)
        if unknown := [key for key in value if key not in parts]:
            if not incoming:  # the name came out of the result
                raise Wrong("it has a field that was not declared")
            name = str(unknown[0]).encode(errors="replace").decode()
            raise Wrong("there is no such field", name)
        if missing := [key for key in required if key not in value]:
            raise Wrong("it is missing", missing[0])
        return dict(value)

    def load(value: Any) -> Any:
        return make({k: at(k, parts[k].load, one) for k, one in checked(value, True).items()})

    def dump(value: Any) -> Any:
        return {k: at(k, parts[k].dump, one) for k, one in checked(take(value), False).items()}

    schema = {
        "type": "object",
        "properties": {name: part.schema for name, part in parts.items()},
        "required": required,
        "additionalProperties": False,
    }
    return Shape(schema, load, dump)


def as_held(result: Any) -> Any:
    """What the class refuses, as a model would have sent it and Jay holds it."""
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        result = dataclasses.asdict(result)
    elif dump := getattr(result, "model_dump", None):
        result = dump(mode="json")
    return json.loads(json.dumps(result, default=str))
