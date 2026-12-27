"""The steps of a script that `FakeJay` plays, as a test writes them."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ._reading import UnshownBytes
from ._tool import Tool
from .abilities import Ability


@dataclass(frozen=True)
class Step:
    """One step of a script: made by the functions below."""

    what: str
    given: Any = None
    function: Tool[..., Any] | None = None

    def __repr__(self) -> str:
        return f"{self.what} {self.function.name}" if self.function else self.what


def calls(function: Tool[..., Any], /, **arguments: Any) -> Step:
    """The agent calls one of its functions, with arguments as `FakeJay.call` takes them."""
    return Step("calls", arguments, function)


def reads(rows: list[dict[str, Any]], *, queries: bool = False) -> Step:
    """The agent reads with `data` or `queries`, and is given these rows. `queries`: it read
    approved queries, of an agent that may do both.
    """
    return Step("reads", (rows, queries))


def reads_skill(name: str) -> Step:
    """The agent reads one of its skills, by its name."""
    return Step("reads_skill", name)


def uses(ability: Ability, rows: list[dict[str, Any]]) -> Step:
    """The agent uses one of Jay's abilities, such as `forecast`, and is given these rows. For
    `data`, `queries` and `ask_person` write `reads` and `asks`.
    """
    return Step("uses", (ability.name, rows))


def asks(question: str, *, why: str, to: str | None = None) -> Step:
    """The agent asks a person. The task waits until `replies`, or the program, answers. `why`
    is what it saw that makes it ask. With several roles, `to` says which: "role:quality".
    """
    return Step("asks", (question, why, to))


def replies(words: str | bool) -> Step:
    """The person replies to what the task asked: before an `ask_first` call, True or False."""
    return Step("replies", words)


def no_answer() -> Step:
    """Nobody answers what the task asked, and its time is over: the task ends `no_answer`."""
    return Step("no_answer")


def costs(usd: int | Decimal | str) -> Step:
    """This much money is used: `run.cost_usd` adds up, and at the agent's limit the task waits."""
    if isinstance(usd, (bool, float)):
        raise ValueError("costs takes an int, a Decimal or a text, never a float")
    return Step("costs", Decimal(usd))


def gives(result: object) -> Step:
    """The agent gives its result. The class and the checks may send it back."""
    return Step("gives", result)


def anew(why: str) -> Step:
    """The first step of a further task in a conversation: it does not go on with what was said
    before, for "version", "rights", "reads_gone" or "too_long".
    """
    if why not in ("version", "rights", "reads_gone", "too_long"):
        raise ValueError('anew takes "version", "rights", "reads_gone" or "too_long"')
    return Step("anew", why)


def makes_report(name: str, data: bytes | None = None) -> Step:
    """The agent makes a report with its `reports` ability: `run.files` holds the newest one,
    and `save` writes `data`, or a small empty PDF.
    """
    return Step("makes_report", (name, None if data is None else UnshownBytes(data)))


def judges(*verdicts: str) -> Step:
    """The second reading of the result just given, where the agent has `done_when`: for each of
    its lines "holds", "not" or "cannot_tell", or "not_read" alone. It follows a `gives` whose
    result passed the class and the checks.
    """
    if verdicts != ("not_read",) and not set(verdicts) <= {"holds", "not", "cannot_tell"}:
        raise ValueError('judges takes "holds", "not" or "cannot_tell" a line, or "not_read"')
    return Step("judges", verdicts)
