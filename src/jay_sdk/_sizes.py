"""Jay's sizes that `FakeJay` holds (`contract/agents.json`, `calls.json`, the answers' route),
and the question before a call as they shape it.
"""

from __future__ import annotations

import inspect
import json
from typing import Any

from ._errors import Refused, ToolError
from ._tool import Tool

MAX_TASK, MAX_OUTPUT, MAX_ANSWER, MAX_QUESTION = 8000, 262144, 1000, 1000
MAX_KEY = 200  # characters of a key in a result
# Bytes of a declaration of all a program's agents. A task's and an answer's own limit (128 KB)
# is past what their characters can take.
MAX_DECLARED = 8 * 1048576
MAX_ROWS, MAX_ROWS_BYTES = 10_000, 8 * 1048576  # of all the sets of one call


def words_taken(said: str, most: int, what: str) -> None:
    """Jay's rule for a task's and an answer's words: not blank, and not over `most`."""
    if not said.strip() or len(said) > most:
        why = f"{what} is 1 to {most:,} characters, not blank"
        raise Refused(why, "invalid_request", status=422)


def rows_given(sets: list[Any]) -> None:
    """Raises what the agent is told where Jay would not give its function these sets."""
    size = len(json.dumps(sets, ensure_ascii=False, default=str, separators=(",", ":")).encode())
    if sum(map(len, sets)) > MAX_ROWS or size > MAX_ROWS_BYTES:
        raise ToolError("a set over 10,000 rows or 8 MB is not given to a function: ask for less")


def _read(value: object) -> str:
    """An argument on its own line of a question: a text as it is, anything else as JSON."""
    if isinstance(value, str) and value.isprintable():
        return value
    return json.dumps(value, ensure_ascii=False)


def every_value(tool: Tool[..., Any], given: dict[str, Any]) -> dict[str, Any]:
    """What the function will get, in its parameters' order: one that was left out with its
    default, a set of rows by the number of them.
    """
    takes = tool.definition()["input_schema"]["properties"]
    values: dict[str, Any] = {}
    for name in inspect.signature(tool).parameters:
        if name in tool.rows:
            many = len(given.get(name, ()))
            values[name] = f"{many} row" if many == 1 else f"{many} rows"
        elif name in takes:  # not a `ToolContext`
            values[name] = given.get(name, takes[name].get("default"))
    return values


def question(description: str, arguments: dict[str, Any]) -> str | None:
    """What a person is asked before a call. The arguments are never cut: the description gives
    way, and None says that they alone do not fit.
    """
    lines = "\n".join(f"{name}: {_read(value)}" for name, value in arguments.items())
    if len(lines) > MAX_QUESTION:
        return None
    room = max(MAX_QUESTION - len(lines) - 1, 0)
    return "\n".join(filter(None, (description[:room], lines)))
