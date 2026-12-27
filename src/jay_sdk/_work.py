"""How a result was reached, as a check of an agent may be told it: `bridge` of
`contract/agent_runs.json`.

What a call was given and gave back is in no `repr`: it holds values.
"""

from __future__ import annotations

import copy
import inspect
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ._tool import Tool, _json

MAX_CALLS, MAX_BYTES = 100, 1048576  # of what a check is given: the oldest calls go


@dataclass(frozen=True)
class WorkCall:
    """One call of a function of the agent. `result` is None where `ok` is false. `cut`: its
    result was too long to keep, or could not be written, and is None; or only the first rows of
    it are there. A check has not seen such a result whole.
    """

    tool: str
    arguments: dict[str, Any] = field(repr=False)  # without a set of `Rows`
    ok: bool
    result: Any = field(repr=False)
    cut: bool = False


@dataclass(frozen=True)
class WorkQuestion:
    """A question the agent asked of its own: the role, and whether it was answered."""

    to: str
    answered: bool


@dataclass(frozen=True)
class Work:
    """The agent's calls and questions, in their order. `whole` is false where the oldest
    calls are left out: Jay keeps 100, and 1 MB.
    """

    calls: tuple[WorkCall, ...]
    questions: tuple[WorkQuestion, ...]
    whole: bool


def _loaded(load: Callable[[Any], Any], sent: Any) -> Any:
    """What does not load is kept as it was sent: a check may never look at that call."""
    try:
        return load(sent)
    except Exception:  # a class's own rule raises what it likes
        return copy.deepcopy(sent)


def _defaults(tool: Tool[..., Any]) -> dict[str, Any]:
    """The function's own, of the parameters that a call may leave out."""
    takes = tool.definition()["input_schema"]["properties"]
    parameters = inspect.signature(tool).parameters
    return {
        name: copy.deepcopy(parameters[name].default)
        for name in takes
        if parameters[name].default is not inspect.Parameter.empty
    }


def read_work(sent: dict[str, Any], tools: Sequence[Tool[..., Any]]) -> Work:
    """What Jay sends, with each call as its function takes and gives it."""
    named = {one.name: one for one in tools}
    calls = []
    for one in sent["calls"]:
        tool = named[one["tool"]]
        arguments = {**_defaults(tool), **_loaded(tool._arguments.load, one["arguments"])}
        result = _loaded(tool._result.load, one["result"]) if one["ok"] else None
        calls.append(WorkCall(tool.name, arguments, one["ok"], result, bool(one.get("cut"))))
    questions = (WorkQuestion(one["to"], one["answered"]) for one in sent["questions"])
    return Work(tuple(calls), tuple(questions), sent["whole"])


def sent_work(
    calls: list[dict[str, Any]], questions: list[dict[str, Any]], result: object
) -> dict[str, Any]:
    """`work` as Jay would send it beside `result`, for a trial."""
    kept = calls[-MAX_CALLS:]
    room = MAX_BYTES - len(_json(result)) - len(_json(questions))
    while kept and len(_json(kept)) > room:
        kept = kept[1:]
    return {"calls": kept, "questions": questions, "whole": len(kept) == len(calls)}
