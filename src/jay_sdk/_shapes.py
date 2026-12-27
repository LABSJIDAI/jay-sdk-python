"""The types a tool's function may say, and the shape of each."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import MISSING, InitVar, dataclass, fields, is_dataclass
from enum import Enum
from types import NoneType, UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin, get_type_hints

from ._model import shape_of_model
from ._values import SCALARS, Shape, choice, fits, list_of, map_of, maybe, record
from ._worked import UNCALLED, Mark


class Rows(list[dict[str, Any]]):
    """A parameter of this type receives a whole set from Jay, beside the arguments."""


@dataclass(frozen=True)
class ToolContext:
    """A parameter of this type is told of the call."""

    call_id: str
    run_id: str | None  # the run as you know it; None when a person tries the tool
    environment: str
    person: str  # who asks, as an id that says nothing else of them


def shape_of(hint: Any, mode: str, inside: tuple[type, ...] = ()) -> Shape:
    """The shape of a type, or a TypeError that says why it has none.

    `mode` is Pydantic's: "validation" for what comes in, "serialization" for what goes out.
    """
    if get_origin(hint) is Annotated:
        of, *extras = get_args(hint)
        if any(isinstance(one, type) and issubclass(one, Mark) for one in extras):
            raise TypeError(UNCALLED)
        shape = shape_of(of, mode, inside)
        said: dict[str, Any] = {one.key: one.value for one in extras if isinstance(one, Mark)}
        words = next((extra for extra in extras if isinstance(extra, str)), None)
        if words is not None:
            said["description"] = words
        return shape._replace(schema={**shape.schema, **said}) if said else shape
    if hint is None:
        hint = NoneType
    if hint is Rows or hint is ToolContext:
        raise TypeError(f"{hint.__name__} is a parameter's own type, not a part of another")
    if isinstance(hint, type) and hint in SCALARS:
        return SCALARS[hint]
    origin, args = get_origin(hint), get_args(hint)
    if origin in (Union, UnionType):
        others = [one for one in args if one is not NoneType]
        if len(others) == 1:
            return maybe(shape_of(others[0], mode, inside))
    elif origin is Literal:
        return choice(list(args), list(args))
    elif origin is list and len(args) == 1:
        return list_of(shape_of(args[0], mode, inside))
    elif origin is dict and len(args) == 2 and args[0] is str:
        return map_of(shape_of(args[1], mode, inside))
    elif isinstance(hint, type):
        if issubclass(hint, Enum):
            return choice([member.value for member in hint], list(hint))
        if callable(getattr(hint, "model_json_schema", None)):
            return shape_of_model(hint, mode)
        if hint in inside:
            raise TypeError(f"{hint.__name__} holds itself")
        within = (*inside, hint)
        if is_dataclass(hint):
            return _dataclass(hint, mode, within)
        if issubclass(hint, dict) and hasattr(hint, "__required_keys__"):
            return _typed_dict(hint, mode, within)
    raise TypeError(f"{getattr(hint, '__name__', hint)!s} cannot be said in a shape")


def _part(name: str, hint: Any, mode: str, inside: tuple[type, ...]) -> Shape:
    """A field's shape; where there is none, the error says which field."""
    try:
        return shape_of(hint, mode, inside)
    except Exception as error:
        raise TypeError(f"{name}: {error}") from None


def _dataclass(cls: Any, mode: str, inside: tuple[type, ...]) -> Shape:
    hints = get_type_hints(cls, include_extras=True)
    if any(one is InitVar or isinstance(one, InitVar) for one in hints.values()):
        raise TypeError(f"{cls.__name__} has an InitVar")
    made = getattr(cls.__init__, "__code__", None)
    if made is None or made.co_filename != "<string>":  # as `@dataclass` writes its own
        raise TypeError(f"{cls.__name__} has an __init__ of its own")
    every = fields(cls)
    if any(not one.init for one in every):
        raise TypeError(f"{cls.__name__} has a field with init=False")
    parts = {one.name: _part(one.name, hints[one.name], mode, inside) for one in every}
    required = [
        one.name for one in every if one.default is MISSING and one.default_factory is MISSING
    ]

    def take(value: Any) -> dict[str, Any]:
        fits(isinstance(value, cls), f"a {cls.__name__}", value)
        return {name: getattr(value, name) for name in parts}

    return record(parts, required, lambda got: cls(**got), take)


def _typed_dict(cls: Any, mode: str, inside: tuple[type, ...]) -> Shape:
    parts: dict[str, Shape] = {}
    required: list[str] = []
    for name, hint in get_type_hints(cls, include_extras=True).items():
        # In an annotation written as text, 3.10 does not see these in `__required_keys__`.
        mark = getattr(get_origin(hint), "_name", None)
        if mark in ("Required", "NotRequired"):
            hint = get_args(hint)[0]
        if mark == "Required" or (mark != "NotRequired" and name in cls.__required_keys__):
            required.append(name)
        parts[name] = _part(name, hint, mode, inside)
    return record(parts, required, dict, lambda value: value)


def hint_of(function: Callable[..., Any], annotation: Any) -> Any:
    """An annotation as a type.

    Read on a stand-in with no defaults: on 3.10 `get_type_hints` of the function itself makes
    a parameter with a default of None optional, and newer versions do not.
    """

    def holder() -> None:
        pass

    holder.__annotations__ = {"it": annotation}
    names = getattr(inspect.unwrap(function), "__globals__", {})
    return get_type_hints(holder, names, include_extras=True)["it"]
