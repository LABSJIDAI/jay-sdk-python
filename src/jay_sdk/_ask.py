"""`jay.ask`: a question nobody prepared, and what may be read of its run.

The shapes are in `contract/runs.json`. The words of an answer are in no error and no repr.
"""

from __future__ import annotations

import math
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar, cast, overload
from urllib.parse import quote

from ._errors import (
    ApprovalRequired,
    ClosedKinds,
    JayError,
    NoEvidence,
    NotReady,
    Refused,
    RunFailed,
    UnverifiedAnswer,
)
from ._reading import UNTIL, Cut, Unshown
from ._result import Result, _bad

if TYPE_CHECKING:
    from ._client import Jay

T = TypeVar("T")

LONG_WAIT = 25  # seconds Jay is asked to hold one look at a run
LINE_MARGIN = 10.0  # how much longer the line is waited for than Jay is asked to
PACE = 1.0  # between looks that came back at once with nothing new
LOOK_AGAIN = 60.0  # at most this between two looks, however long Jay says
START_GRACE = 2.0  # how far past `timeout` the start's own line is waited for
_WORD = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_ENDED = ("succeeded", "failed", "cancelled")
_now = time.monotonic


@dataclass(frozen=True)
class Step:
    """What Jay did: the step's name and the tool's, never words of the question or answer."""

    step: str
    tool: str | None
    number: int  # from 1, in the run's own order


def unshown(text: T) -> T:
    return cast(T, Unshown(text)) if isinstance(text, str) else text


@dataclass(frozen=True)
class _Run:
    """A run as Jay last gave it."""

    id: str
    state: str
    outcome: str
    code: str  # "" where Jay gave none
    words: str | None = field(repr=False)
    kinds: tuple[str, ...]
    steps: tuple[Step, ...]
    sets: dict[int, int | None]  # n -> rows

    @property
    def ended(self) -> bool:
        return self.outcome != "pending" or self.state in _ENDED


class Waited:
    """What waits for something Jay does: a question's answer and an agent's task."""

    _jay: Jay
    _deadline: float
    _looked = -math.inf  # the last look after the time

    def _look(
        self,
        cut: Cut,
        path: Callable[[int], str],
        take: Callable[[dict[str, Any]], tuple[bool, bool]],
        deadline: float,
    ) -> bool:
        """One look; after its time one more, which Jay does not hold. `path` takes the seconds
        Jay is asked to wait; `take` says whether it has ended and whether there was anything
        new. False: the time is over and it has not ended.
        """
        from . import _query

        deadline = min(deadline, UNTIL.get())
        began = _now()
        left = deadline - began
        wait = math.ceil(max(0.0, min(LONG_WAIT, left)))
        if left <= 0:  # asked again after `NotReady`: at the same pace as before
            cut.done.wait(max(0.0, self._looked + PACE - began))
            self._looked = _now()
        try:
            body = _asked(
                self._jay,
                "GET",
                path(wait),
                None,
                cut,
                wait=wait + LINE_MARGIN,
                until=deadline,
            )
        except Refused as no:
            if no.code == "too_many_requests":
                if left > 0:
                    pause = min(max(PACE, no.retry_after or 0), LOOK_AGAIN)
                    cut.done.wait(max(0.0, min(pause, deadline - _now())))
                    return True
            elif not _query._gone(no) or _now() < deadline:
                raise
        else:
            try:
                ended, new = take(body)
            finally:
                body.clear()  # it holds words, and an error would keep it in its traceback
            if ended:
                return True
            if left > 0:
                if not new and _now() - began < PACE:
                    cut.done.wait(max(0.0, min(PACE, deadline - _now())))
                return True
        return False


class Answer(Waited):
    """One question's run. What is read of it waits for its end; its repr shows no words."""

    def __init__(self, jay: Jay, run: _Run, deadline: float) -> None:
        self._jay, self._run, self._deadline = jay, run, deadline
        self._guard = threading.Lock()

    def __repr__(self) -> str:
        return f"Answer(run_id={self._run.id!r}, outcome={self._run.outcome!r})"

    @property
    def answer(self) -> str:
        """The words, where each figure in them was found in what Jay read."""
        return self._words("answered")

    @property
    def unverified_answer(self) -> str:
        """The words, also where a figure was not found or nothing was read."""
        return self._words("answered", "unverified", "no_evidence")

    @overload
    def rows(self, *, set: int | None = None, part: bool = False) -> list[dict[str, Any]]: ...
    @overload
    def rows(self, kind: type[T], *, set: int | None = None, part: bool = False) -> list[T]: ...
    def rows(
        self, kind: type[Any] = dict, *, set: int | None = None, part: bool = False
    ) -> list[Any]:
        """The rows of one set the answer read, as `Result.rows` gives them."""
        return self._rows(kind, set, part, Cut())

    def progress(self) -> Iterator[Step]:
        """Each step once, as it comes, until the run ends."""
        told = 0
        while True:
            for step in self._after(told):
                told = step.number
                yield step
            if self._run.ended:
                return
            self._poll(Cut())

    def _after(self, number: int) -> list[Step]:
        return [step for step in self._run.steps if step.number > number]

    def _last(self) -> int:
        return self._run.steps[-1].number if self._run.steps else 0

    def cancel(self) -> None:
        """Ask the run to stop; one that has ended stays as it ended."""
        self._cancel(Cut())

    def _cancel(self, cut: Cut) -> None:
        self._seen(_run(_asked(self._jay, "POST", f"{self._path()}/cancel", None, cut)))

    def _seen(self, run: _Run) -> None:
        with self._guard:
            if not self._run.ended:  # a look that comes late changes nothing
                self._run = run

    def _path(self) -> str:
        return f"/sdk/v1/runs/{quote(self._run.id, safe='')}"

    def _words(self, *outcomes: str) -> str:
        self._wait()
        if self._run.outcome not in outcomes:
            raise _error(self._run)
        if self._run.words is None:
            raise _unusable()
        return str(self._run.words)  # a plain one, which prints

    def _wait(self) -> None:
        while not self._run.ended:
            self._poll(Cut())

    def _poll(self, cut: Cut) -> None:
        """One look at the run."""
        had = self._last()

        def path(wait: int) -> str:
            return f"{self._path()}?wait={wait}&seen={had}"

        def take(body: dict[str, Any]) -> tuple[bool, bool]:
            self._seen(_run(body))
            return self._run.ended, self._last() != had

        if not self._look(cut, path, take, self._deadline):
            raise _late(
                f"the run {self._run.id} has not ended in time; it goes on, and asking "
                "again with the same key= finds it (pass key= to have one)",
                self._run.id,
            )

    def _rows(self, kind: type[Any], wanted: int | None, part: bool, cut: Cut) -> list[Any]:
        self._wait()
        if self._run.outcome not in ("answered", "unverified"):
            raise _error(self._run)
        sets = self._run.sets
        if wanted is None and not sets:
            return []
        if wanted is None and len(sets) == 1:
            [wanted] = sets
        if wanted not in sets:
            listed = ", ".join(
                f"{n} ({'?' if rows is None else rows} rows)" for n, rows in sets.items()
            )
            raise ValueError(f"name one of the answer's sets with set=: {listed or 'it has none'}")
        return self._table(wanted, cut).rows(kind, part=part)

    def _table(self, n: int, cut: Cut) -> Result:
        from . import _query

        def get(after: Any) -> dict[str, Any]:
            more = "" if after is None else f"&after={quote(str(after), safe='')}"
            return _asked(self._jay, "GET", f"{self._path()}/rows?set={n}{more}", None, cut)

        ran = {"key": self._run.id, "version": 1, "system": ""}  # a set is no query's read
        pages = _query._pages(get, ("columns",))
        return _query._result([{**page, "query": ran, "sample": False} for page in pages])


def ask(jay: Jay, question: str, key: str | None, timeout: float, cut: Cut | None = None) -> Answer:
    if key is None:
        key = uuid.uuid4().hex  # this call's own tries go under one key
    _check_key(key)
    _check_time(timeout)
    cut = cut or Cut()
    deadline = _now() + timeout
    # Over the token, the line and every try: each of them has a longer wait of its own.
    alarm = threading.Timer(min(timeout, 600.0) + START_GRACE, cut.cut)
    alarm.daemon = True
    alarm.start()
    try:
        body = _asked(
            jay,
            "POST",
            "/sdk/v1/runs",
            {"question": unshown(question)},
            cut,
            headers={"Idempotency-Key": key},
            until=deadline,
        )
    except Refused as no:
        _say_key(no, key)
        raise
    finally:
        alarm.cancel()
    return Answer(jay, _run(body), deadline)


def _say_key(no: Refused, key: str) -> None:
    """A start that may have reached Jay says the key that finds it."""
    if not no.status or (no.status >= 500 and no.code != "held"):  # Jay may have taken it
        no.args = (f"{no}; it was sent with key={key}: asking again with it costs nothing twice",)


def _late(said: str, run_id: str) -> NotReady:
    late = NotReady(said, "not_ready")
    late.run_id = run_id
    return late


def _check_time(timeout: object) -> None:
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not timeout >= 0:
        raise _bad("timeout", "must be seconds, 0 or more; math.inf waits for the end")


def _check_key(key: object) -> None:
    if not isinstance(key, str) or not _WORD.fullmatch(key):
        raise _bad("key", "must be 1 to 64 of A-Z a-z 0-9 . _ : -")


def _asked(
    jay: Jay,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    cut: Cut,
    **more: Any,
) -> dict[str, Any]:
    from . import _query
    from ._session import as_jay_errors

    with as_jay_errors():
        got = _query._send(jay, method, path, body, cut, **more)
    if isinstance(got.get("answer"), str):
        got["answer"] = Unshown(got["answer"])  # before any frame that may raise holds it
    return got


def _run(body: dict[str, Any]) -> _Run:
    try:
        run_id, state, outcome = body["id"], body["state"], body["outcome"]
        code, words = body["code"], body["answer"]
        if not all(_WORD.fullmatch(word) for word in (run_id, state, outcome)):
            raise ValueError
        if words is not None and not isinstance(words, str):
            raise ValueError
        return _Run(
            id=run_id,
            state=state,
            outcome=outcome,
            code=code if isinstance(code, str) and _WORD.fullmatch(code) else "",
            words=words,
            kinds=tuple(kind for kind in body["kinds"] if _WORD.fullmatch(kind)),
            steps=tuple(
                Step(str(one["step"]), one["tool"], int(one["number"])) for one in body["steps"]
            ),
            sets={int(one["n"]): one["rows"] for one in body["sets"]},
        )
    except (KeyError, TypeError, ValueError):
        pass
    raise _unusable()  # outside the `except`, whose error may hold the answer


def _unusable() -> Refused:
    return Refused("Jay's answer cannot be used", "bad_answer", status=200)


def _error(run: _Run) -> JayError:
    """What an outcome other than the one asked for raises. It holds none of the words."""
    read = "; .unverified_answer has its words"
    where = f" (run {run.id})"
    if run.outcome == "unverified":
        said = f"not every figure of the answer was found in what Jay read{read}{where}"
        return UnverifiedAnswer(said, run.outcome)
    if run.outcome == "no_evidence":
        return NoEvidence(f"Jay read nothing the answer rests on{read}{where}", run.outcome)
    if run.outcome == "approval_required":
        said = f"the question needs a person's approval in Jay{where}"
        return ApprovalRequired(said, run.outcome)
    if run.outcome == "refused":
        why = ""  # the answer alone does not say which of the two it was
        if run.kinds:
            why = ": these kinds of data may not go to this project, or the company's own check "
            why += f"held the answer: {', '.join(run.kinds)}"
        elif run.code == "policy_refused":
            why = ": the company's rules keep a kind of data it needs from every model"
        said = f"Jay refused the question{why}{where}"
        no = ClosedKinds(said, "refused")
        no.kinds = run.kinds
        return no
    code = run.code or run.outcome
    return RunFailed(f"the run ended with no answer ({code}){where}", code)
