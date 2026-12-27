"""What a read gives: the list of queries, and the rows of one."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, TypeVar, overload

from ._errors import InvalidArguments, JayError, NotWhole

T = TypeVar("T")

_WHY = {
    "rows": "there are more rows than one answer holds",
    "values": "long values were cut",
    "size": "the answer was too large",
    "masked": "some values are masked",
}


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))  # 3.10 does not read `Z`


_READERS: dict[str, Callable[[Any], Any]] = {
    "decimal": lambda value: Decimal(str(value)),
    "integer": lambda value: int(str(value)),  # 5.7 is refused, not cut to 5
    "float": float,
    "date": date.fromisoformat,
    "datetime": _moment,  # a source's times have no zone, and none is added
    "time": time.fromisoformat,
}


def _as_money(value: Any) -> Any:
    """A `Decimal` where it is a number; else as Jay gave it, so that a sum over it fails."""
    try:
        number = Decimal(str(value))  # a float through its text: 0.1 is 0.1
    except ArithmeticError:
        return value
    return number if number.is_finite() else value


def _bad(name: str, why: str) -> InvalidArguments:
    no = InvalidArguments(f"the value of {name} {why}", "invalid_arguments")
    no.parameter = name
    return no


def _as_sent(name: str, value: object) -> str | int:
    """A value as the door reads it. A float is refused: it is not an exact amount."""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        return f"{value:f}"
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    kind = type(value).__name__
    raise _bad(name, f"cannot be a {kind}: give text, a whole number, a Decimal or a date")


@dataclass(frozen=True)
class Query:
    """One approved query. `name` is by language; `params` and `columns` are as Jay gives them."""

    key: str
    version: int
    name: dict[str, str]
    description: str
    area: str
    system: str
    params: list[dict[str, Any]]
    columns: list[dict[str, Any]]
    types_known: bool
    sample: bool  # this caller gets made-up rows from it


class Queries(list[Query]):
    """The queries that may be read. `reading` is `closed` until the company's owner opens it."""

    def __init__(self, found: list[Query], reading: str = "open") -> None:
        super().__init__(found)
        self.reading = reading

    def __repr__(self) -> str:
        if self.reading == "closed":
            return "Queries([]): reading is closed until the company's owner opens it in Jay"
        return f"Queries({[query.key for query in self]})"


class Result:
    """One read. `rows` gives them; its repr shows none."""

    def __init__(
        self,
        *,
        key: str,
        version: int,
        system: str,
        columns: list[dict[str, Any]],
        rows: list[list[Any]],
        why_part: str | None,
        whole: bool,
        read_at: datetime,
        sample: bool,
    ) -> None:
        self.key, self.version, self.system = key, version, system
        self.columns = columns  # {"name": ..., "type": ..., "kind": ...}
        self.whole, self.why_part = whole, why_part
        self.read_at, self.sample = read_at, sample
        self._rows = rows

    def __repr__(self) -> str:
        return (
            f"Result(key={self.key!r}, version={self.version}, rows={len(self._rows)}, "
            f"whole={self.whole}, sample={self.sample})"
        )

    @overload
    def rows(self, *, part: bool = False) -> list[dict[str, Any]]: ...
    @overload
    def rows(self, kind: type[T], *, part: bool = False) -> list[T]: ...
    def rows(self, kind: type[Any] = dict, *, part: bool = False) -> list[Any]:
        """The rows, as dicts or as `kind`: a dataclass, a pydantic class, or a like one.

        A result that is not whole raises `NotWhole` unless `part` is given.
        """
        if not self.whole and not part:
            why = self.why_part or ""
            said = _WHY.get(why, "part of it is missing")
            raise NotWhole(
                f"the result is not whole ({why}): {said}; rows(part=True) takes it", why
            )
        make = getattr(kind, "model_validate", None)
        if make is None and dataclasses.is_dataclass(kind):
            wanted = {field.name for field in dataclasses.fields(kind) if field.init}
            names = [column["name"] for column in self.columns]
            # a default would stand for a column that is not there, and a sum would be 0
            if self._rows and (lacking := sorted(wanted - set(names))):
                raise JayError(
                    f"rows do not fit {kind.__name__}: no column for {', '.join(lacking)}; "
                    f"the columns are: {', '.join(names)}",
                    "row_does_not_fit",
                )
            make = lambda row: kind(**{n: v for n, v in row.items() if n in wanted})  # noqa: E731
        elif make is None and kind is not dict:
            make = lambda row: kind(**row)  # noqa: E731
        made: list[Any] = []
        for at, values in enumerate(self._rows, 1):
            got = self._one(at, values, kind, make)
            if isinstance(got, _Unfit):
                del values, made  # no value stays in a traceback's frames
                raise got.error
            made.append(got)
        return made

    def _one(
        self, at: int, values: list[Any], kind: type[Any], make: Callable[[Any], Any] | None
    ) -> Any:
        row = {}
        for column, value in zip(self.columns, values, strict=True):
            name, read = column["name"], _READERS.get(column["type"] or "")
            if column["kind"] == "money" and value is not None:  # whatever its type says
                value = _as_money(value)
            elif read is not None and value is not None:
                try:
                    value = read(value)
                except Exception:
                    # a cut or masked value stays as it came, in a part that was asked for
                    if self.why_part not in ("values", "masked"):
                        value = _NOT_READ
            if value is _NOT_READ:
                return _Unfit(JayError(f"row {at}: {name} is not a {column['type']}", "bad_answer"))
            row[name] = value
        if make is None:
            return row
        # Told outside the `except`: the error it caught may hold the row.
        try:
            return make(row)
        except Exception as failure:
            why = type(failure).__name__
        said = f"row {at} does not fit {kind.__name__} ({why}); the columns are: {', '.join(row)}"
        return _Unfit(JayError(said, "row_does_not_fit"))


@dataclass(frozen=True)
class _Unfit:
    """A row's refusal, handed up so that the frame that holds the row is not in it."""

    error: JayError


_NOT_READ = object()
