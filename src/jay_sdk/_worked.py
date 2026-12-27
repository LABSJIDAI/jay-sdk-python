"""The words on a field of an agent's result that say what its number is.

Jay reads them: see the marks of `contract/agents.json`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, TypeVar

from ._errors import JayError

_T = TypeVar("_T")


UNCALLED = "write Percent() and Places(n), with the call"


@dataclass(frozen=True)
class Mark:
    """One word for a field's schema."""

    key: str
    value: int | bool

    def __get_pydantic_json_schema__(self, core_schema: Any, handler: Any = None) -> dict[str, Any]:
        """Pydantic asks this. Of a mark written without its call it asks the class, and then
        there is no `handler`.
        """
        if handler is None:
            raise TypeError(UNCALLED)
        return {**handler(core_schema), self.key: self.value}


# `Worked[Decimal]` is a `Decimal` to Python and to a type checker.
Worked = Annotated[_T, Mark("x-jay-worked", True)]
# what `help(Worked)` says
Worked.__doc__ = """`Worked[X]` marks a field of an agent's result that the agent works out or
words itself: Jay does not look for it in what was read, and shows it as worked out. To your code
it is an `X`.
"""


class Percent(Mark):
    """`Annotated[Decimal, Percent()]`: the number is a percentage, in hundredths."""

    def __init__(self) -> None:
        super().__init__("x-jay-percent", True)


class Places(Mark):
    """`Annotated[Decimal, Places(2)]`: a cell may be rounded to this many places to be it."""

    def __init__(self, places: int) -> None:
        if type(places) is not int or not 0 <= places <= 20:
            raise JayError("Places takes a whole number from 0 to 20", "shape_refused")
        super().__init__("x-jay-places", places)


def unmarked(schema: dict[str, Any]) -> dict[str, Any]:
    """A tool's shape as Jay is told it: the marks mean something in an agent's result alone."""
    made = {key: value for key, value in schema.items() if not key.startswith("x-jay-")}
    if "properties" in made:
        made["properties"] = {name: unmarked(one) for name, one in made["properties"].items()}
    for key in ("items", "additionalProperties"):
        if isinstance(made.get(key), dict):
            made[key] = unmarked(made[key])
    if "anyOf" in made:
        made["anyOf"] = [unmarked(one) for one in made["anyOf"]]
    return made
