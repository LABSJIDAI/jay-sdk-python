"""What Jay says of a task, read from its answers. The shapes are in `contract/agent_runs.json`;
no word of a task, a question or a turn goes into an error or a repr.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, TypeVar

from ._ask import _WORD
from ._errors import Line, Refused
from ._result import _moment

_R = TypeVar("_R")


@dataclass(frozen=True)
class Event:
    """One thing that happened in a task. It holds names, times and sums, never contents."""

    n: int
    at: datetime
    kind: str
    step: int | None
    name: str | None
    milliseconds: int | None
    usd: Decimal | None
    outcome: str | None


@dataclass(frozen=True)
class Figure:
    """A number of the result and where it was found: `end` is found, from_function, worked,
    not_found or not_judged.
    """

    path: str = field(repr=False)  # it may hold a key of the result
    value: str = field(repr=False)
    end: str
    set: str | None
    column: str | None


@dataclass(frozen=True)
class Question:
    """What the task asks. `about` is `question`, or `call` for a function that asks first.
    `why`: what the agent saw that makes it ask; None for a call.
    """

    id: str
    about: str
    text: str = field(repr=False)
    choices: tuple[str, ...] = field(repr=False)
    until: datetime
    why: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Turn:
    """What the model was given or did in one step."""

    step: int
    who: str
    name: str | None
    text: str = field(repr=False)


@dataclass(frozen=True)
class _Snap:
    """A task as Jay last gave it."""

    id: str
    agent: str
    state: str
    waits_for: str | None
    wait_until: datetime | None
    held_until: datetime | None  # not in an older Jay's answer
    reason: str | None
    question: Question | None
    steps: int
    cost_usd: Decimal
    figures: tuple[Figure, ...]
    kinds: tuple[str, ...]
    last_event: int
    limits: dict[str, Any]
    output: Any = field(repr=False)
    unfinished: dict[str, Any] | None = field(repr=False)
    check: str | None = None  # the broken check's name, where `reason` is check_broke
    conversation: str | None = None  # these four are not in an older Jay's answer
    anew: str | None = None
    files: tuple[tuple[str, str], ...] = field(default=(), repr=False)  # id, name
    said_unread: int = 0


def _snapshot(body: Any) -> _Snap:
    snap = None
    try:
        asked = body["question"]
        snap = _Snap(
            id=_word(body["id"]),
            agent=_word(body["agent"]),
            state=_word(body["state"]),
            waits_for=_maybe(_word, body["waits_for"]),
            wait_until=_maybe(_moment, body["wait_until"]),
            held_until=_maybe(_moment, body.get("held_until")),
            reason=_maybe(_word, body["reason"]),
            question=None
            if asked is None
            else Question(
                _word(asked["id"]),
                _word(asked["about"]),
                str(asked["text"]),
                tuple(str(one) for one in asked["choices"]),
                _moment(asked["until"]),
                None if asked.get("why") is None else str(asked["why"]),
            ),
            steps=int(body["steps"]),
            cost_usd=Decimal(body["cost_usd"]),
            figures=tuple(
                Figure(str(one["path"]), str(one["value"]), one["end"], one["set"], one["column"])
                for one in body["figures"]
            ),
            kinds=tuple(_word(kind) for kind in body["kinds"]),
            last_event=int(body["last_event"]),
            limits=dict(body.get("limits") or {}),
            check=_maybe(_word, body.get("check")),
            conversation=_maybe(_word, body.get("conversation")),
            anew=_maybe(_word, body.get("anew")),
            files=tuple((_word(f["id"]), str(f["name"])) for f in body.get("files") or ()),
            said_unread=int(body.get("said_unread") or 0),
            output=body["output"],
            unfinished=None
            if body["unfinished"] is None
            else {
                "output": body["unfinished"]["output"],
                "lines": tuple(
                    Line(
                        one["field"], one["check"], str(one["says"]), _maybe(_word, one.get("why"))
                    )
                    for one in body["unfinished"]["lines"]
                ),
            },
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        pass
    if isinstance(body, dict):
        body.clear()  # before any traceback keeps it
    body = asked = None
    if snap is None:
        raise _unusable()  # outside the `except`, whose error may hold contents
    return snap


def _events(body: dict[str, Any]) -> tuple[list[Event], str]:
    try:
        state = _word(body["state"])
        events = [
            Event(
                n=int(one["n"]),
                at=_moment(one["at"]),
                kind=str(one["kind"]),
                step=one["step"],
                name=one["name"],
                milliseconds=one["milliseconds"],
                usd=None if one["usd"] is None else Decimal(one["usd"]),
                outcome=one["outcome"],
            )
            for one in body["events"]
        ]
        return events, state
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        pass
    raise _unusable()


def _word(text: Any) -> str:
    if not isinstance(text, str) or not _WORD.fullmatch(text):
        raise ValueError
    return text


def _maybe(read: Callable[[Any], _R], value: Any) -> _R | None:
    return None if value is None else read(value)


def _unusable() -> Refused:
    return Refused("Jay's answer cannot be used", "bad_answer", status=200)
