"""`jay.agents`: a task for an agent, followed, answered, stopped and its result taken.

The shapes are in `contract/agent_runs.json`. No word of a task, a question, a result or a
turn goes into an error, a repr or a log.
"""

from __future__ import annotations

import math
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from . import _ask, _query
from ._agent import Agent, _ran
from ._agent_data import Event, Figure, Question, Turn, _events, _Snap, _snapshot, _unusable
from ._agent_result import _loaded, _why
from ._agent_shown import give_back, shown, take_dev_key
from ._ask import _WORD, Waited, _asked, _check_key, _check_time, _late, _now, _say_key, unshown
from ._conversation import MAX_FILE, Conversation, File
from ._errors import Busy, JayError, NotReady, Refused
from ._reading import UNTIL, Cut
from ._result import _bad

if TYPE_CHECKING:
    from ._client import Jay
    from ._hosting import Hosted

_ENDED = ("done", "not_met", "stopped", "failed")  # a state nobody knows is still going
_KINDS = ("begun", "step_begun", "called", "step_ended", "waits", "answered", "goes_on", "raised",
          "said", "ended")  # fmt: skip
_RUNS = "/sdk/v1/agent-runs"


class AgentRun(Waited):
    """One task. What it says of itself is what Jay last gave; `wait`, `events`, `output` and
    `stop` look again. As a context manager it ends this process's serving, not the task.
    """

    def __init__(
        self, jay: Jay, snap: _Snap, agent: Agent[Any] | None, release: Hosted | None
    ) -> None:
        self._jay, self._snap, self._agent, self._release = jay, snap, agent, release
        self._told = 0
        self._goes_on = False  # it was there already, and has not ended
        if snap.state in _ENDED:
            self._close()

    def __repr__(self) -> str:
        return f"AgentRun(id={self.id!r}, state={self.state!r})"

    def __enter__(self) -> AgentRun:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._close()

    @property
    def id(self) -> str:
        return self._snap.id

    @property
    def state(self) -> str:
        return self._snap.state

    @property
    def waits_for(self) -> str | None:
        return self._snap.waits_for

    @property
    def wait_until(self) -> datetime | None:
        return self._snap.wait_until

    @property
    def held_until(self) -> datetime | None:
        """Till when Jay holds the task, None while nothing does: it will go on all the same."""
        return self._snap.held_until

    @property
    def reason(self) -> str | None:
        return self._snap.reason

    @property
    def check(self) -> str | None:
        """The broken check's name, where the task ended `check_broke`."""
        return self._snap.check

    @property
    def question(self) -> Question | None:
        return self._snap.question

    @property
    def steps(self) -> int:
        return self._snap.steps

    @property
    def cost_usd(self) -> Decimal:
        return self._snap.cost_usd

    @property
    def figures(self) -> tuple[Figure, ...]:
        return self._snap.figures

    @property
    def conversation(self) -> str | None:
        """The id of the conversation it is in."""
        return self._snap.conversation

    @property
    def anew(self) -> str | None:
        """Why it does not go on with what was said before: `version`, `rights`, `reads_gone`
        or `too_long`. None where it does, and until its first step has begun.
        """
        return self._snap.anew

    @property
    def said_unread(self) -> int:
        """Lines said to it that no step has read; above 0 once it has ended, they never were."""
        return self._snap.said_unread

    @property
    def files(self) -> tuple[File, ...]:
        """The task's newest report, where it can be sent now."""
        return tuple(File(self, ident, name) for ident, name in self._snap.files)

    def say(self, words: str) -> None:
        """Say something to a task at work: its next step reads it. It answers no question."""
        words = unshown(words)  # the caller's own word for it is gone from this frame
        self._say(words, Cut())

    def events(self, *, after: int | None = None, timeout: float | None = None) -> Iterator[Event]:
        """Each event as it comes, until the task has ended and there is no more. `after` is a
        number to go on from; without it, after the last one this object gave. After `timeout`
        seconds it raises `NotReady`, as `wait` does, and the task goes on.
        """
        told = self._told if after is None else after
        until = _deadline(timeout)
        while True:
            batch, last, over = self._batch(told, Cut(), until)
            for event in batch:
                self._told = event.n
                yield event
            told = max(told, last)
            if over:
                self._close()
                return

    def wait(self, timeout: float | None = None) -> AgentRun:
        """Until the task has ended. A task that waits for a person has not: after `timeout`
        seconds it raises `NotReady`, and the task goes on.
        """
        self._wait(timeout, Cut())
        return self

    @property
    def output(self) -> Any:
        """The result, waited for: an object of the agent's class, or plain data where the task
        was not begun with the `Agent`. It raises `NotMet`, `RunFailed`, `ClosedKinds` or
        `RunStopped` where there is none.
        """
        self._wait(None, Cut())
        return self._output()

    @property
    def unfinished_output(self) -> Any:
        """The result of a task that ended `not_met`: an object of the agent's class where it
        fits, else the plain data that Jay holds. None for any other task. It never raises for
        what the result holds.
        """
        self._wait(None, Cut())
        return self._unfinished()

    def transcript(self) -> list[Turn]:
        """What the model was given and did, in `test`."""
        return self._transcript(Cut())

    def stop(self) -> None:
        """Stop the task at its next step; one that has ended stays as it ended."""
        self._stop(Cut())

    def answer(self, question: Question | str, words_or_choice: str | bool) -> bool:
        """Answer what the task asks: one of the question's choices, or words where it gave
        none; a question `about` a `call` takes True or False (by its id only while it still
        waits). False is returned where it was
        answered already with something else, or its time is over; the same answer sent again
        is True again.
        """
        words_or_choice = unshown(words_or_choice)
        return self._answer(question, words_or_choice, Cut())

    def _path(self) -> str:
        return f"{_RUNS}/{quote(self.id, safe='')}"

    def _close(self) -> None:
        if release := self._release:
            self._release = None
            release()

    def _see(self, body: dict[str, Any], *, close: bool = True) -> None:
        snap = _snapshot(body)
        if self._snap.state not in _ENDED:  # a look that comes late changes nothing
            self._snap = snap
        if close and self._snap.state in _ENDED:
            self._close()

    def _served(self, cut: Cut) -> None:
        """Raises what ended the serving, unless the task has ended all the same."""
        if not self._release:
            return
        try:
            self._release.check()
        except JayError:
            if self.state not in _ENDED:
                with suppress(JayError):
                    self._refresh(cut)
            if self.state not in _ENDED:
                raise

    def _refresh(self, cut: Cut, until: float = math.inf) -> None:
        more = {}
        if until != math.inf:  # a Jay that is silent does not hold a wait past its time
            more = {"until": until, "wait": min(max(until - _now(), 2.0), _query.READ_WAIT)}
        self._see(_asked(self._jay, "GET", self._path(), None, cut, **more))

    def _batch(
        self, after: int, cut: Cut, until: float = math.inf
    ) -> tuple[list[Event], int, bool]:
        """The events after `after`, the last number among them, and whether that was all."""
        got: list[Event] = []
        seen = {"last": after, "over": False, "stale": False}

        def take(body: dict[str, Any]) -> tuple[bool, bool]:
            events, state = _events(body)
            got.extend(one for one in events if one.kind in _KINDS)
            if events:
                seen["last"] = events[-1].n
            seen["over"] = state in _ENDED and not events
            seen["stale"] = bool(events) or state != self.state
            return bool(seen["over"]), bool(events)

        self._served(cut)
        path = f"{self._path()}/events?after={after}&wait="
        # what came is given before the time is said to be over; the second round is for a task
        # that ended between the last look for events and the one at the task
        for again in (False, True):
            if self._look(cut, lambda wait: f"{path}{wait}", take, until) or seen["last"] > after:
                break
            try:
                self._refresh(cut, until)
                fresh = True
            except JayError:
                fresh = False
            if again or not fresh or self.state not in _ENDED:
                raise self._not_ready(fresh)
        # the question, the reason: what the events do not carry
        # events that were read are given at once: one look, and no waiting for the next
        unread = bool(seen["stale"]) and not self._catch_up(cut, _now() if got else until)
        if unread and seen["over"] and self.state not in _ENDED:  # never an end that was not read
            raise self._not_ready(False)
        return got, int(seen["last"]), bool(seen["over"])

    def _wait(self, timeout: float | None, cut: Cut) -> None:
        deadline = _deadline(timeout)
        if self.state in _ENDED:
            self._close()  # one this object stopped is still served
            return
        fresh = self._catch_up(cut, deadline)
        while self.state not in _ENDED:
            self._served(cut)
            after = self._snap.last_event
            stale = False

            def take(body: dict[str, Any]) -> tuple[bool, bool]:
                nonlocal stale
                events, state = _events(body)
                stale = bool(events) or state != self.state
                return state in _ENDED, stale

            def path(wait: int, after: int = after) -> str:
                return f"{self._path()}/events?after={after}&wait={wait}"

            in_time = self._look(cut, path, take, deadline)
            if stale:
                fresh = self._catch_up(cut, deadline)
            late = not in_time or (not fresh and _now() >= deadline)
            if late and self.state not in _ENDED:
                raise self._not_ready(fresh)

    def _catch_up(self, cut: Cut, until: float) -> bool:
        """Look at the task; False where it could not be and the time is over."""
        while True:
            try:
                self._refresh(cut, until)
                return True
            except Refused as no:
                if _for_now(no):
                    left = until - _now()
                    if left > 0:
                        if cut.done.wait(min(no.retry_after or 0, left, _ask.LOOK_AGAIN)):
                            raise
                        continue
                elif not (_query._gone(no) and _now() >= until):
                    raise
                return False  # the loop says `NotReady`

    def _not_ready(self, fresh: bool) -> NotReady:
        """`fresh`: the task was read just now, so what it waits for may be said."""
        if self.state in _ENDED:
            said = f"the task {self.id} has ended, but not all its events were read in time; "
            return _late(said + "jay.agents.get finds it", self.id)
        waits = f"; it waits for {self.waits_for}" if fresh and self.waits_for else ""
        if waits and self.wait_until:
            waits += f" until {self.wait_until.isoformat()}"
        if fresh and self.held_until:
            waits += f"; Jay holds it until {self.held_until.isoformat()}"
        said = f"the task {self.id} has not ended in time{waits}; it goes on, and "
        return _late(said + "jay.agents.get finds it", self.id)

    def _output(self) -> Any:
        snap = self._snap
        if snap.state != "done":
            raise _why(snap, self._agent._output.schema if self._agent else None)
        if snap.output is None:
            raise JayError(f"the result of task {snap.id} is no longer kept", "gone")
        return _loaded(self._agent, snap.output)

    def _unfinished(self) -> Any:
        unfinished = self._snap.unfinished
        if unfinished is None:
            return None
        try:
            return _loaded(self._agent, unfinished["output"])
        except JayError as no:
            return no.data  # type: ignore[attr-defined]

    def _transcript(self, cut: Cut) -> list[Turn]:
        with _or_later(self.id):
            body = _asked(self._jay, "GET", f"{self._path()}/transcript", None, cut)
        try:
            turns = [
                Turn(one["step"], one["who"], one["name"], str(one["text"]))
                for one in body["turns"]
            ]
        except (KeyError, TypeError):
            turns = None
        body.clear()
        if turns is None:
            raise _unusable()
        return turns

    def _say(self, words: str, cut: Cut) -> None:
        if not isinstance(words, str):
            raise _bad("words", "is a text")
        body = {"id": str(uuid.uuid4()), "words": words}  # the same id on every try
        with _newer():
            got = _asked(self._jay, "POST", f"{self._path()}/said", body, cut, utf8=True)
        if got.get("taken") is not True:
            raise _unusable()
        # `said_unread` is true when `say` returns. The line was taken: a failed look says nothing.
        with suppress(JayError):
            self._refresh(cut, _now() + self._jay._timeout)

    def _download(self, ident: str, format: str, lang: str | None, cut: Cut) -> bytes:
        more = f"&lang={lang}" if lang else ""
        path = f"{self._path()}/files/{quote(ident, safe='')}?format={format}{more}"
        try:
            got = _asked(self._jay, "GET", path, None, cut, busy=True, file=MAX_FILE)
        except Busy as no:  # here `busy` is about the file, not the project's tasks
            after = f"; try again in {no.retry_after} seconds" if no.retry_after else ""
            no.args = (f"a file is being made{after}",)
            raise
        return got["file"]  # type: ignore[no-any-return]

    def _stop(self, cut: Cut) -> None:
        # ending the serving waits for a function that runs, and asking to stop does not
        body = _asked(self._jay, "POST", f"{self._path()}/stop", None, cut)
        self._see(body, close=False)

    def _answer(self, question: Question | str, said: str | bool, cut: Cut) -> bool:
        if not isinstance(said, (str, bool)):
            raise _bad("words_or_choice", "is a text, or True or False")
        asked = question if isinstance(question, Question) else None
        ident = question.id if isinstance(question, Question) else question
        if asked is None:
            if self.question is None or self.question.id != ident:
                with _or_later(self.id):
                    self._refresh(cut)
            asked = self.question if self.question and self.question.id == ident else None
        if isinstance(said, bool):
            if not (asked and asked.about == "call" and asked.choices):
                raise _bad("words_or_choice", _YES_OR_NO)
            said = asked.choices[0 if said else 1]  # the first choice of a call is the yes
        chooses = bool(asked and asked.choices)
        body = {
            "question_id": ident,
            "choice": said if chooses else None,
            "note": None if chooses else said,
        }
        got = _asked(self._jay, "POST", f"{self._path()}/answers", body, cut)
        return got.get("taken") is True


_YES_OR_NO = "True and False answer a question about a call that still waits: pass the question"


@contextmanager
def _newer() -> Iterator[None]:
    """A call an older Jay has no route for says so."""
    try:
        yield
    except Refused as no:
        known = ("agent_run_unknown", "conversation_unknown", "not_on_project")
        if no.status == 404 and no.code not in known:
            from ._access import _OLDER  # here: it loads the keys, as below

            no.args = (_OLDER,)
        raise


def _for_now(no: Refused) -> bool:
    """Jay's `unavailable` with its `Retry-After`: the task cannot be looked at for now."""
    return no.status == 503 and no.code == "unavailable" and no.retry_after is not None


@contextmanager
def _or_later(run_id: str) -> Iterator[None]:
    """A task that cannot be looked at for now is not ready: it has not failed."""
    try:
        yield
    except Refused as no:
        if not _for_now(no):
            raise
        said = f"the task {run_id} cannot be looked at for now; ask again later"
        raise _late(said, run_id) from None


def _deadline(timeout: float | None) -> float:
    """When a look gives up: the caller's `timeout`, or an earlier one already running."""
    if timeout is None:
        return UNTIL.get()
    _check_time(timeout)
    return min(_now() + timeout, UNTIL.get())


class Agents:
    """`jay.agents`."""

    def __init__(self, jay: Jay) -> None:
        self._jay = jay

    def run(self, agent: Agent[Any] | str, task: str, *, key: str | None = None) -> AgentRun:
        """Give `agent` a task. The same `key` with the same words gives the task that is there,
        also after the agent changed, and costs nothing twice. An `Agent` object on a
        developer's laptop is served by this process while the task is followed.
        """
        task = unshown(task)  # the caller's own word for it is gone from this frame
        return shown(self._run(agent, task, key, Cut()))

    def conversation(self, agent: Agent[Any] | str, id: str | None = None) -> Conversation:
        """Tasks that go on with each other, for an agent declared with `conversations=True`:
        a new one, or the one of `id`.
        """
        return Conversation(self, agent, id)

    def get(self, run_id: str) -> AgentRun:
        """A task this program began, by its id."""
        return self._get(run_id, Cut())

    def _run(
        self,
        agent: Agent[Any] | str,
        task: str,
        key: str | None,
        cut: Cut,
        conversation: str | None = None,
    ) -> AgentRun:
        if key is not None:
            _check_key(key)
        _ran()
        declared = agent if isinstance(agent, Agent) else None
        slug = declared.slug if declared else agent
        release = self._host(declared) if declared else None
        dev = os.environ.get("JAY_DEV_PID", "") if key is None else ""
        sent = ""
        try:
            while True:
                sent = key or (take_dev_key(dev, agent, task) if dev else uuid.uuid4().hex)
                body = {"agent": slug, "key": sent, "task": task, "digest": None}
                if conversation:  # a task alone sends nothing an older Jay does not know
                    body["conversation"] = conversation
                try:
                    got = _asked(self._jay, "POST", _RUNS, body, cut)
                except Refused as no:
                    # a key that stands for another task: the next one of these words
                    if dev and no.code == "key_used":
                        continue
                    raise
                snap = _snapshot(got.get("run"))
                reused = bool(got.get("reused"))
                # shortcut: one request for each ended task with these words at every start,
                # until Jay says `too_many_requests`; then ask it for the last one
                if not (dev and reused and snap.state in _ENDED):
                    break
            echo = snap.conversation
            # SQL Server gives a kept id back in capitals.
            if conversation and (echo is None or conversation.lower() not in ("new", echo.lower())):
                from ._access import _OLDER  # here: it loads the keys

                left = "was stopped"
                try:  # once: it goes on without what was said before, and costs money
                    _asked(self._jay, "POST", f"{_RUNS}/{quote(snap.id, safe='')}/stop", None, cut)
                except JayError:
                    left = "may still run"
                why = f"Jay did not say that task {snap.id} is in the conversation; the task "
                why += f"{left}. {_OLDER}"
                raise Refused(why, "bad_answer", status=200)
        except BaseException as failure:
            if dev:
                give_back(sent)
            if release:
                release()
            if isinstance(failure, Refused):
                _say_key(failure, sent)
            raise
        run = AgentRun(self._jay, snap, declared, release)
        run._goes_on = reused and snap.state not in _ENDED
        return run

    def _get(self, run_id: str, cut: Cut) -> AgentRun:
        _ran()
        if not isinstance(run_id, str) or not _WORD.fullmatch(run_id):
            raise _bad("run_id", "is a task's id")
        with _or_later(run_id):
            got = _asked(self._jay, "GET", f"{_RUNS}/{quote(run_id, safe='')}", None, cut)
        return AgentRun(self._jay, _snapshot(got), None, None)

    def _erase(self, ident: str, cut: Cut) -> None:
        _ran()
        path = f"/sdk/v1/agent-conversations/{quote(ident, safe='')}"
        with _newer():
            try:
                _asked(self._jay, "DELETE", path, None, cut)
            except Refused as no:
                # sent again after a lost answer: the first one erased it
                if not (no.code == "conversation_unknown" and no.resent):
                    raise

    def _host(self, agent: Agent[Any]) -> Hosted | None:
        from . import _hosting

        return _hosting.host(self._jay, agent)
