"""What Jay refuses of a result that a trial can tell too: its size, a long key, a number that
a function only gave back as it was given it, and what the agent's checks say.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

from ._agent import Agent, TryAgain
from ._call import where
from ._errors import Line
from ._sizes import MAX_KEY, MAX_OUTPUT
from ._track import _say
from ._work import sent_work

ONLY_GIVEN = "A function only gave back this number as it was given it."
_PLAIN = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_MARKS = ("x-jay-worked", "x-jay-percent", "x-jay-places")


def untaken(result: object) -> str | None:
    """Why Jay does not take this result at all: it costs no round, and no check is asked."""
    left = [("result", result)]
    while left:
        path, one = left.pop()
        if isinstance(one, dict):
            if any(len(str(key)) > MAX_KEY for key in one):
                return f"a key under {path} is longer than {MAX_KEY} characters"
            left += [(f"{path}.{key}", inner) for key, inner in one.items()]
        elif isinstance(one, list):
            left += [(f"{path}.{n}", inner) for n, inner in enumerate(one)]
    try:  # as Jay measures it: with the spaces
        size = len(json.dumps(result, ensure_ascii=False).encode(errors="surrogatepass"))
    except (TypeError, ValueError):
        return None
    return f"the result is over {MAX_OUTPUT:,} bytes" if size > MAX_OUTPUT else None


def _number(value: object) -> Decimal | None:
    if isinstance(value, str) and not _PLAIN.fullmatch(value):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _numbers(value: object, name: str = "") -> Iterator[tuple[str, Decimal]]:
    """Every number under `value` with the last key on the way to it."""
    if isinstance(value, dict):
        for key, one in value.items():
            yield from _numbers(one, str(key).rsplit(".", 1)[-1])
    elif isinstance(value, (list, tuple)):
        for one in value:
            yield from _numbers(one, name)
    elif (number := _number(value)) is not None:
        yield name, number


def _chosen(value: object, open_: list[dict[str, Any]]) -> bool:
    """Whether the value is one of the developer's own choices in every branch it may be in."""
    typed = [one for one in open_ if one.get("type", "null") != "null"]
    return bool(typed) and all(
        value in one.get("enum", ()) or ("const" in one and value == one["const"]) for one in typed
    )


def _figures(
    root: dict[str, Any], schemas: list[dict[str, Any]], value: object, path: str
) -> Iterator[tuple[str, Decimal]]:
    """The result's numbers by their paths, but those under a mark."""
    open_: list[dict[str, Any]] = []
    while schemas:
        one = schemas.pop()
        if any(mark in one for mark in _MARKS):
            return
        if ref := one.get("$ref"):
            schemas.append(root.get("$defs", {}).get(ref.rsplit("/", 1)[-1], {}))
        schemas += one.get("anyOf", [])
        open_.append(one)
    if isinstance(value, dict):
        for key, item in value.items():
            under = [
                s
                for one in open_
                if isinstance(
                    s := one.get("properties", {}).get(key, one.get("additionalProperties")), dict
                )
            ]
            yield from _figures(root, under, item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for n, item in enumerate(value):
            under = [one["items"] for one in open_ if isinstance(one.get("items"), dict)]
            yield from _figures(root, under, item, f"{path}[{n}]")
    elif (
        not _chosen(value, open_)
        and (number := _number(value)) is not None
        and (not isinstance(value, str) or any(one.get("format") == "decimal" for one in open_))
    ):  # a text is no figure
        yield path, number


def echoed(
    schema: dict[str, Any],
    result: object,
    reads: list[list[dict[str, Any]]],
    calls: list[dict[str, Any]],
) -> list[str]:
    """The fields whose number stands only where a function gave back, under one name, what it
    was given under it.
    """
    # shortcut: no other number is judged, and a marked field not at all; a whole number
    # under 10 is left out, as Jay does not refuse it either.
    real: set[Decimal] = {n for rows in reads for _, n in _numbers(rows)}
    back: set[Decimal] = set()
    for call in calls:
        if call["ok"]:
            given = set(_numbers(call["arguments"]))
            for name, number in _numbers(call["result"]):
                (back if (name, number) in given else real).add(number)
    only = {n for n in back - real if abs(n) >= 10 or n != n.to_integral_value()}
    return [path for path, n in _figures(schema, [schema], result, "") if n in only]


def judged(
    agent: Agent[Any],
    output: object,
    reads: list[list[dict[str, Any]]],
    calls: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    ruled: Exception | None,
) -> tuple[list[Line], str | None]:
    """The lines that send a result back, or the check that could not be run: `ruled` is what
    the class's own rule raised, and a server's check starts by making that class.
    """
    if figures := echoed(agent.definition()["output_schema"], output, reads, calls):
        return [Line(path, None, ONLY_GIVEN, "only_given") for path in figures], None
    if ruled and agent._checks:
        name = next(iter(agent._checks))
        _say(logging.ERROR, "jay: check trial %s: %s", name, where(ruled))
        return [], name
    work = sent_work(calls, questions, output)
    lines = []
    for name in agent._checks:
        try:
            agent._checked(name, output, work, False)
        except TryAgain as again:
            lines.append(Line(None, name, again.words, "check"))
    return lines, None
