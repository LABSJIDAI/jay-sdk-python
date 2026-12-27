"""An agent: what it is for, what it may use and how its result looks.

Jay thinks; the company's functions and checks run here. What Jay would refuse of a
declaration is refused as it is written (`contract/agents.json`). No word of an instruction,
a result or a check's reason goes into an error, a repr or a log.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from functools import partial
from pathlib import Path
from typing import Any, Generic, TypeVar, overload

from . import _skills, abilities
from ._errors import JayError
from ._hooks import Hooked
from ._shapes import hint_of, shape_of
from ._tool import KINDS, MAX_DESCRIPTION, MAX_NAME, NAME, Tool, _json, title_of
from ._track import _say
from ._values import Wrong
from ._work import Work, read_work
from .abilities import Ability

SLUG = _skills.SLUG
MAX_FUNCTIONS = 20
MAX_CHECKS = 10
MAX_ROLES = 5
MAX_INSTRUCTIONS = 32768
MAX_OUTPUT_SCHEMA = 16384
MAX_WORDS = 500  # of a `TryAgain`
MAX_DONE_WHEN = 10
MAX_DONE_WHEN_CHARACTERS = 200
MODELS, EFFORTS = ("fast", "standard", "strong"), ("low", "medium", "high")
# Jay's abilities that take no role
_PLAIN = {one.name for one in vars(abilities).values() if isinstance(one, Ability)}
MOST = {"steps": 200, "hours": 8, "usd": 20, "questions": 10, "wait_days": 30}
LEAST_USD = Decimal("0.01")  # of the others the least is 1
_PLACES = Decimal("0.0001")  # of a sum, as Jay keeps it

# set while `serve` runs a check of a `live` task
LIVE: ContextVar[bool] = ContextVar("jay_sdk_live", default=False)

_O = TypeVar("_O")
_NOTHING = "a check returns nothing: raise TryAgain"


def _watched(path: Path) -> None:
    """Under `jay dev`: name the file to it, as it is before it is read; `- -` if it is not."""
    if listed := os.environ.get("JAY_DEV_WATCH"):
        with suppress(OSError), open(listed, "a", encoding="utf-8") as out:
            was = "- -"
            with suppress(OSError):
                stat = path.stat()
                was = f"{stat.st_mtime_ns} {stat.st_size}"
            out.write(f"{was} {path.resolve()}\n")


_RAN = "ran"  # the line that says to `jay dev`: this program served, or ran an agent


def _ran() -> None:
    if listed := os.environ.get("JAY_DEV_WATCH"):
        with suppress(OSError), open(listed, "a", encoding="utf-8") as out:
            out.write(f"{_RAN}\n")


class TryAgain(Exception):
    """Raised by a check: `words` go back to the agent, which tries again. 500 characters at
    most: longer is an error in a trial, and is cut in `live`.
    """

    def __init__(self, words: str) -> None:
        if not words.strip() or (len(words) > MAX_WORDS and not LIVE.get()):
            wrong = f"TryAgain takes words for the agent, {MAX_WORDS} characters at most"
            _say(logging.ERROR, "jay: %s", wrong)  # `serve` logs no error's own words
            raise ValueError(wrong)
        super().__init__(words[:MAX_WORDS])
        self.words = words[:MAX_WORDS]

    def __repr__(self) -> str:
        return "TryAgain(...)"


@dataclass(frozen=True)
class Limits:
    """How far one task may go. Left out: 40 steps, 1 hour, 2 USD, 3 questions, 7 days for an
    answer; at most 200, 8, 20, 10 and 30. `usd` is an `int`, a `Decimal` or a text (0.01 the
    least), never a float, which cannot hold a sum of money exactly. A task that reaches `usd`
    waits, and the responsible person may add as much once; nothing else is raised for a task.
    `questions` counts what the agent asks of its own; a yes before an `ask_first` call does
    not count, and `steps` holds those.
    """

    steps: int = 40
    hours: int = 1
    usd: int | Decimal | str = 2
    questions: int = 3
    wait_days: int = 7

    def __post_init__(self) -> None:
        for name, most in MOST.items():
            said = getattr(self, name)
            reach = f"from {LEAST_USD}" if name == "usd" else "a whole number from 1"
            why = f"limits.{name} is {reach} to {most}, {getattr(Limits, name)} where left out"
            if name == "usd":
                why += "; a task that reaches it waits, and the responsible person may add as "
                why += "much once"
            wrong = JayError(why, "limit_refused")
            if name != "usd":
                if type(said) is not int or not 1 <= said <= most:
                    raise wrong
                continue
            try:
                if isinstance(said, (bool, float)):
                    raise TypeError
                sum_ = Decimal(said)
            except (TypeError, ValueError, ArithmeticError):
                raise JayError(
                    "limits.usd is a whole number, a Decimal or a text, never a float, which "
                    "cannot hold a sum of money exactly",
                    "shape_refused",
                ) from None
            if not (sum_.is_finite() and LEAST_USD <= sum_ <= most):
                raise wrong


@dataclass(frozen=True)
class _Check:
    description: str
    function: Callable[..., object]
    wants_work: bool


class Agent(Hooked, Generic[_O]):
    """What Jay is to do for the company, declared once and served with `jay.serve`.

    `instructions` is the text itself; a file is `Path(...)`.

    `title` is the name people read in Jay, as a tool's; without it they read the slug.

    `kinds` names the marked kinds of data the agent needs (personal, salary, cost_margin,
    price); its reads leave out the others.

    `model` is a level, never a name (Jay picks the model behind it): `fast`, `standard` or
    `strong`; `effort` is `low`,
    `medium` or `high`. `done_when` are the lines a result is read against before it is handed
    over. `skills` is a folder of `<name>/SKILL.md`. `conversations` lets a further task go on
    from an earlier one, whose words Jay then keeps longer.

    A path of `instructions` or `skills` is read beside the file in which the call is written:
    `Agent(...)`, `Agent[Plan](...)` or a subclass's `super().__init__(...)`.
    """

    def __init__(
        self,
        slug: str,
        *,
        description: str,
        instructions: str | os.PathLike[str],
        tools: Sequence[Tool[..., Any] | Ability] = (),
        output: type[_O],
        ask_first: Sequence[Tool[..., Any]] = (),
        kinds: Sequence[str] = (),
        limits: Limits | None = None,
        model: str = "standard",
        effort: str | None = None,
        done_when: Sequence[str] = (),
        skills: str | os.PathLike[str] | None = None,
        conversations: bool = False,
        title: str | None = None,
    ) -> None:
        if not (isinstance(slug, str) and len(slug) <= MAX_NAME and SLUG.fullmatch(slug)):
            raise JayError(
                f"agent {slug!r}: a slug is {SLUG.pattern}, {MAX_NAME} characters at most",
                "name_refused",
            )
        self.slug = slug
        self._checks: dict[str, _Check] = {}
        self._hooks: dict[str, Callable[..., object]] = {}

        words = description.strip() if isinstance(description, str) else ""
        if not words:
            raise self._no("description", "words_missing", "say what it does: the owner reads it")
        if _skills.length(words) > MAX_DESCRIPTION:
            raise self._no("description", "too_long", f"over {MAX_DESCRIPTION} characters")
        if title is not None:
            title = title_of(title, partial(self._no, "title"))
        self.title = title

        # a path is relative to the file that makes the agent, not to where it was started
        frame = sys._getframe(1)
        while frame.f_back and frame.f_globals.get("__name__") == "typing":  # `Agent[Plan](...)`
            frame = frame.f_back
        caller = frame.f_globals.get("__file__")  # none in a shell or a notebook: where it runs
        text = self._instructions(instructions, caller)
        for field, listed in (("tools", tools), ("ask_first", ask_first)):
            if not isinstance(listed, (list, tuple)):
                raise self._no(field, "shape_refused", f"a list: {field}=[...]")

        functions: dict[str, Tool[..., Any]] = {}
        abilities: dict[object, dict[str, str]] = {}
        for one in tools:
            if isinstance(one, Tool):
                if one.name in functions:
                    raise self._no("functions", "name_taken", f"two are named {one.name}")
                functions[one.name] = one
            elif isinstance(one, (Ability, str)):
                abilities[one] = self._ability(one)
            else:
                raise TypeError(f"agent {slug}: tools takes functions made with @tool, and Jay's")
        if len(functions) > MAX_FUNCTIONS:
            raise self._no("functions", "too_large", f"{MAX_FUNCTIONS} at most")
        if sum("role" in one for one in abilities.values()) > MAX_ROLES:
            raise self._no("abilities", "too_large", f"{MAX_ROLES} roles at most")
        self.tools = tuple(functions.values())

        for first in ask_first:
            if not any(first is one for one in self.tools):
                raise self._no(
                    "ask_first",
                    "function_unknown",
                    "it names functions of `tools`, by the function itself",
                )

        if not isinstance(kinds, (tuple, list)) or any(kind not in KINDS for kind in kinds):
            raise self._no("kinds", "unknown_kind", f"kinds is a tuple of {', '.join(KINDS)}")

        self._class: Any = output
        try:
            self._output = shape_of(output, "serialization")
            schema = self._output.schema
            if schema.get("type") != "object" or "properties" not in schema:
                raise TypeError("the result is a record: a dataclass, TypedDict or pydantic class")
            size = len(_json(schema))
        except NameError as error:
            why = f"an annotation cannot be resolved: {error}"
            raise self._no("output_schema", "shape_refused", why) from None
        except Exception as error:
            raise self._no("output_schema", "shape_refused", str(error)) from None
        if size > MAX_OUTPUT_SCHEMA:
            raise self._no("output_schema", "too_large", f"over {MAX_OUTPUT_SCHEMA} bytes")

        limits = limits or Limits()
        # never upward; a third of a dollar whole has more digits than Jay takes
        usd = Decimal(limits.usd).quantize(_PLACES, ROUND_DOWN).normalize()
        self._definition: dict[str, Any] = {
            "slug": slug,
            "description": words,
            "instructions": text,
            "functions": [one.definition() for one in self.tools],
            "abilities": list(abilities.values()),
            "ask_first": list(dict.fromkeys(one.name for one in ask_first)),
            "output_schema": schema,
            "kinds": list(dict.fromkeys(kinds)),
            "limits": {**vars(limits), "usd": f"{usd:f}"},
            **({"title": title} if title is not None else {}),  # no part of the version
        }
        if model not in MODELS:
            why = f"a level, never a model's name: {', '.join(MODELS)}"
            raise self._no("model", "shape_refused", why)
        if effort is not None and effort not in EFFORTS:
            raise self._no("effort", "shape_refused", f"one of {', '.join(EFFORTS)}")
        if not isinstance(conversations, bool):
            raise self._no("conversations", "shape_refused", "True or False")
        said = {
            "model": "" if model == "standard" else model,
            "effort": effort,
            "done_when": self._lines(done_when),
            "skills": [] if skills is None else self._read_skills(skills, caller),
            "conversations": conversations,
        }
        # what says nothing is left out, so an agent that uses none keeps its digest
        self._definition.update({key: value for key, value in said.items() if value})

    def __repr__(self) -> str:
        return f"Agent({self.slug!r})"

    def _no(self, field: str, code: str, words: str) -> JayError:
        return JayError(f"agent {self.slug}.{field}: {words}", code)

    def _instructions(self, said: str | os.PathLike[str], caller: str | None) -> str:
        if not isinstance(said, (str, os.PathLike)):
            raise self._no("instructions", "words_missing", "a text, or a Path to one")
        if isinstance(said, str):
            one = said.strip().lower()
            if "\n" not in one and one.endswith((".md", ".txt")):
                why = 'this is a file\'s name: write Path("...")'
                raise self._no("instructions", "words_missing", why)
        try:
            if not isinstance(said, str):
                path = _beside(said, caller)
                _watched(path)
                said = path.read_text("utf-8-sig")  # without the mark some editors write
            size = len(said.encode())
        except OSError as error:
            why = f"it cannot be read: {error.strerror} ({error.filename})"
            raise self._no("instructions", "words_missing", why) from None
        except UnicodeError:  # its own words would hold the text
            raise self._no("instructions", "shape_refused", "it is not UTF-8 text") from None
        if not said.strip():
            raise self._no("instructions", "words_missing", "it has none")
        if size > MAX_INSTRUCTIONS:
            raise self._no("instructions", "too_long", f"over {MAX_INSTRUCTIONS} bytes")
        return said

    def _lines(self, said: Sequence[str]) -> list[str]:
        def no(code: str, words: str) -> JayError:
            return self._no("done_when", code, words)

        if not isinstance(said, (list, tuple)) or not all(isinstance(one, str) for one in said):
            raise no("shape_refused", "a list of lines: done_when=[...]")
        if len(said) > MAX_DONE_WHEN:
            raise no("too_large", f"{MAX_DONE_WHEN} lines at most")
        lines = [one.strip() for one in said]
        for number, line in enumerate(lines, 1):
            if not line:
                raise no("words_missing", f"line {number} is empty")
            if _skills.length(line) > MAX_DONE_WHEN_CHARACTERS:
                why = f"line {number} is over {MAX_DONE_WHEN_CHARACTERS} characters"
                raise no("too_long", why)
            if len(line.splitlines()) > 1:
                raise no("words_refused", f"line {number} has a line break: one line each")
            if code := _skills.unseen(line):
                raise no("words_refused", f"line {number} has a character nobody sees, {code}")
        return lines

    def _read_skills(
        self, said: str | os.PathLike[str], caller: str | None
    ) -> list[dict[str, str]]:
        if not isinstance(said, (str, os.PathLike)):
            raise self._no("skills", "shape_refused", "a folder of <name>/SKILL.md")
        # an empty setting would read the program's own folder
        if not str(said).strip() or Path(said) == Path():
            raise self._no("skills", "words_missing", "an empty path: name the folder")
        try:
            return _skills.read(_beside(said, caller), _watched)
        except JayError as wrong:
            raise self._no("skills", wrong.code, str(wrong)) from None

    def _ability(self, one: Ability | str) -> dict[str, str]:
        if isinstance(one, Ability) and one.name in _PLAIN:
            if one.role is not None:
                raise self._no("abilities", "shape_refused", f"{one.name} takes no role")
            return {"name": one.name}
        if not (isinstance(one, Ability) and one.name == "ask_person"):
            raise self._no("abilities", "ability_unknown", "see jay_sdk.abilities")
        said = one.role if isinstance(one.role, str) else ""
        prefix, _, role = said.partition(":")
        if prefix != "role" or not SLUG.fullmatch(role):  # never repeated: it may be a name
            why = 'a role, as "role:maintenance-lead", never a person'
            raise self._no("abilities", "name_refused", why)
        return {"name": one.name, "role": role}

    @overload
    def check(self, function: Callable[[_O], None]) -> Callable[[_O], None]: ...
    @overload
    def check(self, function: Callable[[_O, Work], None]) -> Callable[[_O, Work], None]: ...
    def check(self, function: Callable[..., None]) -> Callable[..., None]:
        """The company's own rule on a result, as code: `@planner.check`. It raises `TryAgain`
        to send the agent back. Its docstring's first paragraph is what the owner reads. A
        second parameter, a `Work`, is told the calls and questions that led to the result.
        """
        name = getattr(function, "__name__", "")

        def no(code: str, words: str) -> JayError:
            return self._no(f"checks: {name}", code, words)

        if len(name) > MAX_NAME or not NAME.fullmatch(name):
            raise no("name_refused", f"a name is {NAME.pattern}, {MAX_NAME} characters at most")
        if name == "done_when":
            raise no("name_refused", "this name is Jay's own")
        if name in self._checks:
            raise no("name_taken", "there is a check of this name")
        if len(self._checks) >= MAX_CHECKS:
            raise no("too_large", f"{MAX_CHECKS} checks at most")
        first = re.split(r"\n\s*\n", inspect.getdoc(function) or "")[0]
        words = " ".join(first.split())
        if not words:
            raise no("words_missing", "say in its docstring what it holds to")
        if _skills.length(words) > MAX_DESCRIPTION:
            raise no("too_long", f"its first paragraph is over {MAX_DESCRIPTION} characters")
        hints: list[Any] = []
        returns = None
        try:
            signature = inspect.signature(function)  # 3.14 reads the annotations here
            parameters = list(signature.parameters.values())
            if len(parameters) in (1, 2):
                hints = [hint_of(function, one.annotation) for one in parameters]
            if signature.return_annotation is not signature.empty:
                returns = hint_of(function, signature.return_annotation)
        except Exception as error:
            why = f"an annotation cannot be resolved: {error}. A class made inside a function "
            why += "is not found under `from __future__ import annotations`"
            raise no("shape_refused", why) from None
        if (
            inspect.iscoroutinefunction(inspect.unwrap(function))
            or hints not in ([self._class], [self._class, Work])
            or any(
                one.kind not in (one.POSITIONAL_ONLY, one.POSITIONAL_OR_KEYWORD)
                for one in parameters
            )
        ):
            wanted = getattr(self._class, "__name__", "the output class")
            why = f"a check is a plain function of {wanted}, or of {wanted} and Work"
            raise no("shape_refused", why)
        if returns not in (None, type(None)):
            raise no("shape_refused", _NOTHING)
        self._checks[name] = _Check(words, function, len(hints) == 2)
        return function

    def definition(self) -> dict[str, Any]:
        """What Jay is told of the agent."""
        checks = [{"name": k, "description": v.description} for k, v in self._checks.items()]
        said = {**self._definition, "checks": checks}
        if self._hooks:
            said["hooks"] = sorted(self._hooks)
        made: dict[str, Any] = json.loads(_json(said))
        return made

    def _checked(self, name: str, output: object, work: Any, live: bool) -> None:
        """Runs a check on what Jay sent. Holds: returns. Anything else is raised."""
        try:
            value = self._output.load(output)
        except Wrong as wrong:
            path = f"{_known(self._output.schema, wrong.path)}: " if wrong.path else ""
            said = "jay: check %s of agent %s: the result does not fit its class: %s%s"
            _say(logging.ERROR, said, name, self.slug, path, wrong.wanted)
            raise
        check = self._checks[name]
        given = [value, read_work(work, self.tools)] if check.wants_work else [value]
        token = LIVE.set(live)
        try:
            if check.function(*given) is not None:
                _say(logging.ERROR, "jay: check %s of agent %s: %s", name, self.slug, _NOTHING)
                raise TypeError(_NOTHING)
        finally:
            LIVE.reset(token)


def _beside(said: str | os.PathLike[str], caller: str | None) -> Path:
    """A path as it is meant in the file that wrote it, not where the program was started."""
    return Path(caller).parent / said if caller else Path(said)


def _known(schema: dict[str, Any], path: str) -> str:
    """`path` with `*` for every part the shape does not name: a map's key or a field nobody
    declared is data.
    """
    shown = []
    for part in path.split("."):
        under: dict[str, Any] = {}
        name = "*"
        for one in schema.get("anyOf", [schema]):
            if part in one.get("properties", {}):
                under, name = one["properties"][part], part
            elif "items" in one and part.isdigit():
                under, name = one["items"], part
            elif isinstance(one.get("additionalProperties"), dict):
                under = one["additionalProperties"]
        shown.append(name)
        schema = under
    return ".".join(shown)
