"""Try your program with no Jay: no key, no network, nothing on disk."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import TracebackType
from typing import Any

from ._agent import Agent
from ._agent_run import Agents
from ._ask import Answer, _check_key, _check_time, _Run
from ._client import Jay
from ._declare import say_serving, served
from ._errors import JayError, QueryUnknown, Refused, Stopped
from ._fake_agent import _FakeRun
from ._fake_agents import FakeAgents
from ._reading import Cut
from ._result import Queries, Query, Result, _as_sent
from ._script import Step as ScriptStep
from ._script import (
    anew,
    asks,
    calls,
    costs,
    gives,
    judges,
    makes_report,
    no_answer,
    reads,
    reads_skill,
    replies,
    uses,
)
from ._shapes import ToolContext
from ._sizes import MAX_DECLARED
from ._tool import Tool, _json
from ._track import RUN_ID, Run, outcome_of

__all__ = [
    "FakeJay",
    "FakeRun",
    "ScriptStep",
    "anew",
    "asks",
    "calls",
    "costs",
    "gives",
    "judges",
    "makes_report",
    "no_answer",
    "reads",
    "reads_skill",
    "replies",
    "uses",
]


@dataclass(frozen=True)
class FakeRun:
    """A run as Jay would have been told of it."""

    program: str
    outcome: str
    note: str | None
    cost_usd: Decimal | None


class FakeJay(Jay):
    """A `Jay` for a test. `runs` holds the runs that have ended, in order.

    A program named in `stopped` raises `Stopped`, as when its owner stopped it in Jay.
    `answers` are the rows each query gives, by its key; `reads` holds what was read.
    A key in `part` gives a result that is not whole, one in `sample` made-up rows.
    `jay.answers(question, ...)` says what `ask` gives.
    """

    # A test of the package's own sets it: a task then moves only when it is looked at, as
    # with Jay, not inside `run` or `answer`.
    _later = False

    def __init__(
        self,
        *,
        stopped: Collection[str] = (),
        answers: Mapping[str, list[dict[str, Any]]] | None = None,
        part: Collection[str] = (),
        sample: Collection[str] = (),
    ) -> None:
        # Nothing of the client is set up: whatever `track` does not cover fails, and calls nothing.
        if isinstance(stopped, str):  # its letters would be the names
            raise TypeError("stopped is a list of programs' names, not one name")
        for word, keys in (("part", part), ("sample", sample)):
            if isinstance(keys, str):
                raise TypeError(f"{word} is a list of queries' keys, not one key")
            if unknown := sorted(set(keys) - set(answers or {})):
                raise ValueError(f"{word} names a query with no answer: {', '.join(unknown)}")
        self._part, self._sample = frozenset(part), frozenset(sample)
        self.runs: list[FakeRun] = []
        self._stopped = frozenset(stopped)
        self.reads: list[tuple[str, dict[str, Any]]] = []
        self._answers = dict(answers or {})
        self._said: dict[str, tuple[str, list[dict[str, Any]] | None, str]] = {}
        self._scripts: list[list[ScriptStep]] = []  # each task's steps
        self._begun = 0  # tasks that have taken theirs
        # key -> its words, the task, and the conversation it was asked with
        self._tasks: dict[str, tuple[str, _FakeRun, str | None]] = {}
        self._talks: dict[str, list[_FakeRun]] = {}  # the tasks of each conversation

    @property
    def agents(self) -> Agents:
        """As `Jay.agents`: a task plays the script."""
        return FakeAgents(self)

    def script(self, steps: Sequence[ScriptStep], *more: Sequence[ScriptStep]) -> FakeJay:
        """What a task of an agent does, in order: `calls`, `reads`, `reads_skill`, `uses`,
        `makes_report`, `asks`, `replies`, `no_answer`, `costs`, `gives`, `judges` and `anew`. The
        agent's functions, hooks and checks really run.

        With one argument every task plays it. With several, each is one task's steps, taken in
        the order the tasks are begun.
        """
        self._scripts, self._begun = [list(one) for one in (steps, *more)], 0
        return self

    def _next_script(self) -> list[ScriptStep]:
        if len(self._scripts) == 1:
            return self._scripts[0]
        given, at = len(self._scripts), self._begun + 1
        assert at <= given, f"FakeJay.script has steps for {given} tasks, and {at} were begun"
        return self._scripts[at - 1]

    def track(self, program: str, *, run_id: str | None = None) -> AbstractContextManager[Run]:
        """The same call as `Jay.track`."""
        if not isinstance(program, str) or not program:  # `Jay` would report nothing
            raise ValueError("program is not a program's name")
        return _FakeTracked(self, program, run_id)

    def call(self, tool: Tool[..., Any], /, **arguments: Any) -> object:
        """Run `tool` here, as `serve` would: the arguments as Jay sends them (a date is text,
        a set a list of rows), the result as Jay gets it.
        """
        rows = {name: arguments.pop(name) for name in tool.rows if name in arguments}
        context = ToolContext(str(uuid.uuid4()), None, "test", "a-person")
        return tool.call(arguments, rows, context)

    def serve(
        self, *, tools: Sequence[Tool[..., Any]] = (), agents: Sequence[Agent[Any]] = ()
    ) -> None:
        """Checks what `Jay.serve` checks, and Jay's two sizes of a whole set of agents, and
        returns at once: there is no Jay to call them. `call` runs one.
        """
        served(tools, agents)
        say_serving(tools, agents)
        if len(agents) > 10:
            why = "a project has 10 agents at most"
            raise Refused(why, "too_many_agents", status=422)
        if len(_json({"agents": [one.definition() for one in agents]})) > MAX_DECLARED:
            why = "the agents' declarations are over 8 MB"
            raise Refused(why, "payload_too_large", status=413)

    def stop(self) -> None:
        """Nothing is being served."""

    def query(
        self,
        key: str,
        /,
        *,
        system: str | None = None,
        params: dict[str, Any] | None = None,
        **values: Any,
    ) -> Result:
        """The same call as `Jay.query`; the parameters are kept in `reads` as they would go."""
        given = {**(params or {}), **values}
        sent = {name: _as_sent(name, value) for name, value in given.items()}
        if key not in self._answers:
            raise QueryUnknown(f"FakeJay was given no answer for {key}", "query_unknown")
        self.reads.append((key, sent))
        result = _result_of(key, self._answers[key], system or "fake")
        if key in self._part:
            result.whole, result.why_part = False, "rows"
        result.sample = key in self._sample
        return result

    def answers(
        self,
        question: str,
        answer: str = "",
        *,
        rows: list[dict[str, Any]] | None = None,
        outcome: str = "answered",
    ) -> None:
        """What `ask(question)` gives: the words, the rows of its one set and the outcome."""
        self._said[question] = (answer, rows, outcome)

    def ask(self, question: str, *, key: str | None = None, timeout: float = 300.0) -> Answer:
        """The same call as `Jay.ask`; its run has ended."""
        if key is not None:
            _check_key(key)
        _check_time(timeout)
        if question not in self._said:
            raise JayError("FakeJay was given no answer for this question", "question_unknown")
        words, rows, outcome = self._said[question]
        run = _Run(
            id=str(uuid.uuid4()),
            state="succeeded",
            outcome=outcome,
            code="",
            words=words,
            kinds=(),
            steps=(),
            sets={} if rows is None else {1: len(rows)},
        )
        return _FakeAnswer(self, run, rows or [])

    def queries(self) -> Queries:
        """A query for each key in `answers`."""
        return Queries(
            [
                Query(
                    key,
                    1,
                    {"tr": key, "en": key},
                    "",
                    "",
                    "fake",
                    [],
                    [],
                    False,
                    key in self._sample,
                )
                for key in self._answers
            ]
        )

    def __repr__(self) -> str:
        return f"FakeJay(stopped={sorted(self._stopped)})"

    def _record(self, program: str, outcome: str, run: Run) -> None:
        told = run._told("", "")  # the same rules of note and cost; there is no key here
        cost = told.get("cost_usd")
        self.runs.append(
            FakeRun(program, outcome, told.get("note"), None if cost is None else Decimal(cost))
        )


class _FakeAnswer(Answer):
    def __init__(self, jay: FakeJay, run: _Run, rows: list[dict[str, Any]]) -> None:
        super().__init__(jay, run, 0.0)
        self._given = rows

    def _table(self, n: int, cut: Cut) -> Result:
        return _result_of("a question", self._given, "fake")

    def _cancel(self, cut: Cut) -> None:
        """It has ended, and stays as it ended."""


def _result_of(of: str, rows: list[dict[str, Any]], system: str) -> Result:
    """The rows a test wrote, as a read of `of` gives them."""
    names = list(dict.fromkeys(name for row in rows for name in row))
    for at, row in enumerate(rows, 1):
        if lacking := [name for name in names if name not in row]:
            raise ValueError(f"FakeJay's answer for {of}: row {at} lacks {', '.join(lacking)}")
    return Result(
        key=of,
        version=1,
        system=system,
        columns=[{"name": name, "type": None, "kind": "text"} for name in names],
        rows=[[row[name] for name in names] for row in rows],
        whole=True,
        why_part=None,
        read_at=datetime.now(timezone.utc),
        sample=False,
    )


class _FakeTracked(AbstractContextManager[Run]):
    def __init__(self, jay: FakeJay, program: str, run_id: str | None) -> None:
        self._jay = jay
        self._program = program
        self._run_id = run_id
        self._run: Run | None = None

    def __enter__(self) -> Run:
        if self._run is not None:
            raise RuntimeError("a track() block is entered once: call track() for each run")
        given = self._run_id
        valid = isinstance(given, str) and RUN_ID.fullmatch(given) is not None
        run = self._run = Run(given if given is not None and valid else str(uuid.uuid4()))
        if self._program in self._jay._stopped:
            self._jay._record(self._program, "stopped", run)
            raise Stopped("Jay asks this program to stop", "stopped")
        return run

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        assert self._run is not None
        self._jay._record(self._program, outcome_of(exc), self._run)
