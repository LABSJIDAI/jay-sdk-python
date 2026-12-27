"""A class that says its own schema, as a model of Pydantic's does.

Its schema is brought to the words Jay takes, and what Jay sends is held to that shape before
the class sees it: a class's own reading is lax.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_args

from ._values import (
    SCALARS,
    Shape,
    Wrong,
    bounded,
    choice,
    encodes,
    fits,
    list_of,
    map_of,
    maybe,
    need,
    record,
)

# Left out: words that only narrow a value, which the class holds to at the call, and words
# that say nothing of it. A `format` not listed below is left out too.
_LEFT_OUT = {
    "$defs",
    "title",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "uniqueItems",
    "pattern",
}
_AS_SAID = frozenset(("type", "required", "enum", "default", "description"))
_AS_SAID |= {"x-jay-worked", "x-jay-percent", "x-jay-places"}  # Jay's marks on a result
_FORMATS = ("date", "date-time", "decimal")
_TYPES = {
    ("string", None): str,
    ("integer", None): int,
    ("number", None): float,
    ("boolean", None): bool,
    ("null", None): type(None),
    ("string", "date"): date,
    ("string", "date-time"): datetime,
    ("string", "decimal"): Decimal,
}


def _deref(
    schema: Any, defs: dict[str, Any], inside: tuple[str, ...] = ()
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The schema that a `$ref` stands for, and the names it was reached through."""
    if not isinstance(schema, dict):
        raise TypeError("an empty shape cannot be said")
    if "$ref" not in schema:
        return schema, inside
    name = schema["$ref"].rsplit("/", 1)[-1]
    if name in inside:
        raise TypeError(f"{name} holds itself")
    rest = {key: value for key, value in schema.items() if key != "$ref"}
    return _deref({**defs[name], **rest}, defs, (*inside, name))


def _as_text(schema: dict[str, Any]) -> bool:
    """Whether it is a text that nothing else is said of."""
    return schema.get("type") == "string" and not schema.keys() & {"format", "enum", "const"}


def _money_text(schema: dict[str, Any]) -> dict[str, Any]:
    return {**schema, "format": "decimal"} if _as_text(schema) else schema


def _in_jays_words(
    said: dict[str, Any], named: dict[str, Any], beside: dict[str, Any], mode: str
) -> tuple[dict[str, Any], set[int]]:
    """`said`, a schema of `mode`, in Jay's words alone and with each `$ref` written out.

    A Decimal is a number or a text where it comes in and a text where it goes out, so the
    schema of the other mode is read place by place. Aliases would part the two, so they are
    paired by the fields' own names: `named` is `said` under those names, `beside` the other
    mode's. Where `beside` has no such place (a computed field), `said` stands. Two
    consequences: `str | Decimal` reads as money, so a text that is no number is refused;
    `float | Decimal` reads as `float | str`. A field with `Field(exclude=True)` or with a
    serializer of its own is not in the schema of what goes out, or is another thing there, so
    an argument's Decimal in it stays told as a number or a text.

    With the schema come the ids of its places that may be money and could not be told.
    """
    defs, named_defs, other_defs = (one.get("$defs", {}) for one in (said, named, beside))
    unsure: set[int] = set()

    def members(schema: dict[str, Any], of: dict[str, Any]) -> list[dict[str, Any]]:
        return [_deref(one, of)[0] for one in schema.get("anyOf", [schema])]

    def walk(schema: Any, own: Any, other: Any, inside: tuple[str, ...]) -> dict[str, Any]:
        schema, inside = _deref(schema, defs, inside)
        own = _deref(own, named_defs)[0]
        others = (
            members(_deref(other, other_defs)[0], other_defs) if isinstance(other, dict) else []
        )
        kinds = {one.get("type") for one in members(schema, defs)}
        theirs = {one.get("type") for one in others}
        # the side that takes it in says number and string, the side that sends it string alone
        taken, sent = (kinds, theirs) if mode == "validation" else (theirs, kinds)
        money = {"number", "string"} <= taken and "string" in sent and "number" not in sent

        # where a part of this place stands in the other schema
        here: dict[str, Any] = next(
            (one for one in others if one.get("type") == schema.get("type")), {}
        )

        out: dict[str, Any] = {}
        for key, value in schema.items():
            if key in _AS_SAID:
                out[key] = value
            elif key == "const":
                out["enum"] = [value]
            elif key == "format":
                if value in _FORMATS:
                    out[key] = value
            elif key == "properties":
                there = here.get("properties", {})
                if len(value) != len(own[key]):
                    raise TypeError("two of its fields are sent under one name")
                pairs = zip(value.items(), own[key].items(), strict=True)
                out[key] = {}
                for (sent_as, one), (name, same) in pairs:
                    try:
                        out[key][sent_as] = walk(one, same, there.get(name), inside)
                    except TypeError as error:
                        raise TypeError(f"{name}: {error}") from None
            elif key == "items":
                out[key] = walk(value, own[key], here.get("items"), inside)
            elif key == "anyOf":
                # the n-th member of a type stands beside the n-th of that type
                left = list(others)
                out[key] = []
                for one, same in zip(value, own[key], strict=True):
                    kind = _deref(one, defs)[0].get("type")
                    there = next((n for n in left if n.get("type") == kind), None)
                    if there is not None:
                        left.remove(there)
                    out[key].append(walk(one, same, there, inside))
            elif key == "additionalProperties" and (value is False or isinstance(value, dict)):
                there = here.get("additionalProperties")
                out[key] = False if value is False else walk(value, own[key], there, inside)
            elif key not in _LEFT_OUT:
                raise TypeError(f"{key} cannot be said in a shape")

        if money:  # money goes as text, never as a number
            if "anyOf" in out:
                out["anyOf"] = [
                    _money_text(one) for one in out["anyOf"] if one != {"type": "number"}
                ]
            else:
                out = _money_text(out)
        if "anyOf" in out:  # members that differed only in words that were left out
            said_once = [one for n, one in enumerate(out["anyOf"]) if one not in out["anyOf"][:n]]
            out["anyOf"] = said_once
            if len(said_once) == 1:
                del out["anyOf"]
                out.update(said_once[0])
        # a number or a text, and the other side says neither that nor that it is money
        if not money and {"number", "string"} <= taken and not {"number", "string"} <= sent:
            unsure.add(id(out))

        if not out.keys() & {"type", "anyOf", "enum"}:
            raise TypeError("an empty shape cannot be said")
        if out.get("type") == "object":
            if not out.get("additionalProperties"):
                out["additionalProperties"] = False
            elif out.get("properties"):
                raise TypeError("additionalProperties beside properties cannot be said")
        return out

    return walk(said, named, beside, ()), unsure


def _held_to(schema: dict[str, Any], unsure: set[int]) -> Shape:
    """The shape that a schema of `_in_jays_words` says, to check what comes in."""

    def held(one: dict[str, Any]) -> Shape:
        return _held_to(one, unsure)

    if "anyOf" in schema:
        members = schema["anyOf"]
        others = [one for one in members if one != {"type": "null"}]
        if len(others) == 1 < len(members):
            return maybe(held(others[0]))
        either = _any([held(one).load for one in members])
        return _bounded(either) if id(schema) in unsure else either
    if "enum" in schema:
        return choice(schema["enum"], schema["enum"])
    kind = schema["type"]
    if kind == "object":
        if schema["additionalProperties"]:
            return map_of(held(schema["additionalProperties"]))
        parts = {name: held(one) for name, one in schema.get("properties", {}).items()}
        return record(parts, schema.get("required", []), dict, dict)
    if kind == "array":
        if "items" not in schema:
            raise TypeError("an empty shape cannot be said")
        return list_of(held(schema["items"]))
    found = _TYPES.get((kind, schema.get("format"))) if isinstance(kind, str) else None
    if found is None:
        raise TypeError(f"type {kind} cannot be said in a shape")
    return SCALARS[found]


def _any(loads: list[Callable[[Any], Any]]) -> Shape:
    def load(value: Any) -> Any:
        for one in loads:
            try:
                return one(value)
            except Wrong:
                pass
        raise Wrong("it does not fit the shape")

    return Shape({}, load, load)


def _bounded(shape: Shape) -> Shape:
    """A number or a text that may be a Decimal is bounded as one."""

    def load(value: Any) -> Any:
        if isinstance(value, (int, float, str)):
            try:
                number = Decimal(value)
            except ArithmeticError:
                pass  # a text that is no number
            else:
                need(not number.is_finite() or bounded(number), "a number of a usable size")
        return shape.load(value)

    return shape._replace(load=load)


def _writable(value: Any) -> bool:
    if isinstance(value, float):
        return value - value == 0  # neither NaN nor infinite
    if isinstance(value, Decimal):
        return bounded(value)
    if isinstance(value, str):
        return encodes(value)
    if isinstance(value, dict):
        return all(map(_writable, value)) and all(map(_writable, value.values()))
    return not isinstance(value, (list, tuple, set, frozenset)) or all(map(_writable, value))


def read_once(hint: Any) -> bool:
    """Whether a value of `hint` holds what is read only once: a model's `Iterable` or
    `Generator` is given as a generator, which cannot be copied for a hook.
    """
    schema = getattr(hint, "__pydantic_core_schema__", None)
    if isinstance(hint, type) and schema is not None:
        return _has_generator(schema)
    return any(read_once(one) for one in get_args(hint))


def _has_generator(node: object) -> bool:
    if isinstance(node, dict):
        return node.get("type") == "generator" or any(map(_has_generator, node.values()))
    return isinstance(node, list | tuple) and any(map(_has_generator, node))


def shape_of_model(model: Any, mode: str) -> Shape:
    other = "serialization" if mode == "validation" else "validation"
    said = model.model_json_schema(mode=mode)
    named = model.model_json_schema(mode=mode, by_alias=False)
    beside = model.model_json_schema(mode=other, by_alias=False)
    schema, unsure = _in_jays_words(said, named, beside, mode)
    held = _held_to(schema, unsure).load

    def load(value: Any) -> Any:
        held(value)
        try:
            return model.model_validate(value)
        except ValueError as error:
            # Where alone: a validator's own message may hold what must stay here.
            errors = getattr(error, "errors", None)
            path = ".".join(map(str, errors()[0]["loc"])) if errors else ""
            raise Wrong(f"not a valid {model.__name__}", path) from None

    def dump(value: Any) -> Any:
        fits(isinstance(value, model), f"a {model.__name__}", value)
        # Pydantic writes null for a float that is no number.
        need(_writable(value.model_dump()), "what can be written")
        return value.model_dump(mode="json", by_alias=True)

    return Shape(schema, load, dump)
