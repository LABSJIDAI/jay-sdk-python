"""`Jay.serve`: ask Jay for work, run the company's function or check, send back what it gave.

The shapes are in `contract/calls.json`. No argument, row, result or error's text is logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import signal
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from . import _session, _tool
from ._agent import Agent, _ran
from ._call import (
    LET_IN_LATER,
    Call,
    before_call,
    checked,
    cut_at,
    ended,
    labelled,
    orphaned,
    passes,
    run_call,
)
from ._declare import Declared, declare, served
from ._errors import JayError, Refused
from ._hooks import own_copy
from ._reading import UNTIL, Cut
from ._rows import read_sets
from ._shapes import ToolContext
from ._track import _say
from ._values import Wrong

if TYPE_CHECKING:
    from ._client import Jay

PLACES = 4  # calls at once
KEEP_EVERY = 3.0  # seconds between signs of life
KEEP_WAIT = 3.0  # one that hangs must not cost the next: Jay allows 10 s of silence
ASK_AGAIN = 60.0  # while Jay does not let this machine in
END_GRACE = 15.0  # an end is tried again this long past the call's own time
CLAIM_WAIT = 35.0  # Jay holds a claim for 25
SEND_WAIT = 20.0
SPREAD = 10.0  # after a failure the next asking comes at any moment within this
MOST_WAIT = 60.0  # of a `Retry-After`
HUNG_AFTER = 60.0  # past its time by this, a function is taken not to come back
_MOST_ROWS = 16 * 1024 * 1024  # Jay sends 8 MB of rows at most
_MOST_CLAIM = PLACES * 2 * 1024 * 1024  # each a check's: a result and how it was reached
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")

_log = logging.getLogger("jay_sdk")


def serve(
    jay: Jay, tools: Sequence[_tool.Tool[..., Any]], agents: Sequence[Agent[Any]] = ()
) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError(
            "serve blocks, and this thread runs an event loop: call it outside asyncio, or "
            "`await asyncio.to_thread(jay.serve, tools=[...])`"
        )
    named = served(tools, agents)
    if os.environ.get("JAY_COPY"):  # under `jay dev`, whose developer watches the calls
        logging.basicConfig(format="%(asctime)s %(message)s")
        _log.setLevel(logging.INFO)
    if not jay._serving.acquire(blocking=False):
        raise RuntimeError("this Jay serves already: give one `serve` all the tools")
    try:
        server = _Server(jay, named, tools, agents)
        if jay._base != os.environ.get("JAY_DEV_AT"):  # `jay dev` said that one
            _say(logging.INFO, "jay: Jay's address is %s", jay._base)
        with server.session.alone(), _signals(server):
            server.run()
    finally:
        jay._stopping.clear()
        jay._serving.release()


@contextmanager
def _signals(server: _Server) -> Iterator[None]:
    """SIGTERM and Ctrl-C stop `serve`; a second Ctrl-C is the program's own again."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def heard(signum: int, frame: object) -> None:
        # A flag alone: a lock taken here could be one that this same thread holds.
        if server.signalled and signum == signal.SIGINT:
            raise KeyboardInterrupt
        server.signalled = True

    former = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        for number in former:
            signal.signal(number, heard)
        yield
    finally:
        for number, handler in former.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _caller(one: dict[str, Any]) -> str | None:
    """The version (digest) of the agent that made a claimed call; None: the chat's own. Empty:
    an agent is named and its version is not, as by an older Jay.
    """
    digest = one.get("agent_digest")
    if isinstance(digest, str) and digest:
        return digest
    return None if digest is None and one.get("agent") is None else ""


class _Server:
    def __init__(
        self,
        jay: Jay,
        tools: dict[str, _tool.Tool[..., Any]],
        offered: Sequence[_tool.Tool[..., Any]],
        agents: Sequence[Agent[Any]],
    ) -> None:
        self.jay, self.tools = jay, tools  # every function that may be run, by its name
        self.offered, self.agents = offered, agents
        self.session = _session.of(jay)
        self.signalled = False
        self.stopped: Callable[[], bool] = jay._stopping.is_set  # did `jay.stop()` end this one
        _ran()
        self.dev = os.environ.get("JAY_DEV_PID", "")
        self.said = Declared()  # what Jay gave at the last declaring
        self.calls: list[Call] = []  # changed by the claiming thread alone
        self.watchers: list[threading.Thread] = []
        self.closing, self.done = Cut(), threading.Event()
        self.declared = threading.Event()  # set once Jay has taken what is served
        self.error: BaseException | None = None
        self.refused: JayError | None = None  # the last thing Jay refused

    def run(self) -> None:
        claiming = threading.Thread(target=self._claiming, name="jay-serve", daemon=True)
        keeping = threading.Thread(target=self._keeping, name="jay-keep", daemon=True)
        self.session.serving = self
        try:
            claiming.start()
            keeping.start()
            while claiming.is_alive() and not self._asked_to_end():
                claiming.join(0.1)
        finally:
            try:
                self.closing.cut()  # no new call; a wait for work ends now
                claiming.join(SEND_WAIT)
                for watcher in list(self.watchers):
                    while watcher.is_alive():
                        watcher.join(0.1)
                # a company's line about a call is not cut: bounded as its end is
                for call in list(self.calls):
                    while call.telling and call.function and call.function.is_alive():
                        if call.left() + END_GRACE <= 0:
                            break
                        call.function.join(0.1)
            finally:
                self.done.set()
                self.session.serving = None
                self.session.leave()
        if self.error is not None:
            raise self.error

    def _asked_to_end(self) -> bool:
        return self.signalled or self.stopped() or orphaned(self.dev)

    def _send(
        self, method: str, path: str, body: dict[str, Any] | None = None, **how: Any
    ) -> dict[str, Any]:
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode(errors="replace")
        return self.session.send(self.jay, method, path, data, **how)

    def _claiming(self) -> None:
        declared = served = lost = shut = False
        closing = self.closing.done
        try:
            while not closing.is_set():
                try:
                    if not declared:
                        self._declare()
                        declared = served = True
                        self.declared.set()
                    free = PLACES - self._taken()
                    if free <= 0:
                        self._give_up_if_hung()
                        closing.wait(0.1)
                        continue
                    body = self._send(
                        "POST",
                        "/sdk/v1/calls/claim",
                        {"free": free},
                        wait=CLAIM_WAIT,
                        cut=self.closing,
                        most=_MOST_CLAIM,
                    )
                    arrived = time.monotonic()
                    for one in body.get("calls", []):
                        if not (closing.is_set() or self._asked_to_end()):
                            self._begin(one, arrived)
                    if lost or shut:
                        again = "lets this machine in again" if shut else "answers again"
                        _say(logging.WARNING, "jay: Jay %s", again)
                        lost = shut = False
                except JayError as no:  # `Stopped` too
                    if closing.is_set():
                        return
                    self.refused = no
                    if no.code in LET_IN_LATER:
                        if not shut:
                            said = "jay: %s; asking once a minute until Jay lets this machine in"
                            _say(logging.WARNING, said, no)
                        shut, declared = True, False
                        closing.wait(ASK_AGAIN)
                        continue
                    if not isinstance(no, Refused) or not passes(no, served):
                        raise
                    # another copy had the place, or Jay may have restarted
                    if no.code == "another_copy" or not 0 < no.status < 500:
                        declared = False
                    if not lost:
                        _say(logging.WARNING, "jay: %s; asking again until it works", no)
                        lost = True
                    asked = min(no.retry_after or 0, MOST_WAIT)
                    closing.wait(max(random.uniform(0, SPREAD), asked))
        except BaseException as error:
            self.error = error

    def _declare(self, cut: Cut | None = None) -> None:
        put = partial(self._send, "PUT", wait=SEND_WAIT, cut=cut or self.closing)
        self.said = declare(put, self.offered, self.agents, self.said)

    def _taken(self) -> int:
        alive = [c for c in self.calls if c.function is not None and c.function.is_alive()]
        self.calls = [c for c in self.calls if c.held or c in alive]
        self.watchers = [w for w in self.watchers if w.is_alive()]
        return len(alive)

    def _give_up_if_hung(self) -> None:
        if all(c.left() < -HUNG_AFTER for c in self.calls if c.function and c.function.is_alive()):
            raise JayError(
                "every place is held by a function far past its time, which cannot be ended: "
                "the program must be started again",
                "hung",
            )

    def _begin(self, one: dict[str, Any], arrived: float) -> None:
        try:
            call_id, claim_id = str(one["call_id"]), str(one["claim_id"])
            if not (_UUID.fullmatch(call_id) and _UUID.fullmatch(claim_id)):  # goes in a path
                raise ValueError
            seconds = float(one["seconds"])
            name, digest, kind = str(one["tool"]), one["digest"], one["kind"]
        except (KeyError, TypeError, ValueError):
            _say(logging.WARNING, "jay: a call that cannot be read was left")
            return
        for other in self.calls:
            if other.call_id == call_id:  # given again: the earlier claim is another's now
                other.drop()
        run: Callable[[Call], dict[str, Any] | None] | None = None
        label = labelled(name, one.get("agent")) if name in self.tools else "?"
        if kind == "call" and name in self.tools and digest in self.said.functions.get(name, ()):
            if (hooks := self._hooks_for(one, self.tools[name])) is not None:
                run = partial(self._run, tool=self.tools[name], one=one, hooks=hooks)
        elif (
            kind == "check"
            and (agent := self.said.agents.get(str(digest)))
            and name in agent._checks
        ):
            label, run = name, partial(checked, agent=agent, one=one)
        call = Call(call_id, claim_id, label, arrived, arrived + seconds)
        if run:
            call.function = threading.Thread(
                target=self._work,
                args=(call, run),
                name="jay-tool",
                daemon=True,  # one that never returns must not keep the process
            )
            call.function.start()
        else:
            call.end = {"outcome": "not_run"}
            call.over.set()
        self.calls = [*self.calls, call]
        watcher = threading.Thread(target=self._watch, args=(call,), name="jay-watch", daemon=True)
        watcher.start()
        self.watchers.append(watcher)

    def _hooks_for(
        self, one: dict[str, Any], tool: _tool.Tool[..., Any]
    ) -> dict[str, Callable[..., object]] | None:
        """The hooks a call runs under: those of the agent that made it. None: it is not run."""
        if version := _caller(one):
            agent = self.said.agents.get(version)
            if agent is None or agent.slug != one.get("agent") or tool not in agent.tools:
                return None
            return dict(agent._hooks)  # one call, one set: a later registration is the next's
        hooked = any(agent._hooks and tool in agent.tools for agent in self.agents)
        # No version said. An agent's name without it, or a function that only agents have, is
        # not run past the hooks.
        if hooked and (version == "" or tool not in self.offered):
            said = (
                "jay: call %s %s: not run: an agent of this program has hooks on it, and the "
                "call does not say which version of which agent made it"
            )
            _say(logging.WARNING, said, one["call_id"], tool.name)
            return None
        return {}

    def _work(self, call: Call, run: Callable[[Call], dict[str, Any] | None]) -> None:
        # a little before its time, so that the function's own `except` can still answer
        UNTIL.set(call.deadline - min(1.0, (call.deadline - call.began) / 10))
        try:
            call.finish(run(call))
        finally:
            call.over.set()

    def _run(
        self,
        call: Call,
        tool: _tool.Tool[..., Any],
        one: dict[str, Any],
        hooks: dict[str, Callable[..., object]],
    ) -> dict[str, Any] | None:
        """How the call ended; None where it must not be run any more."""
        try:
            arguments = one["arguments"]
            try:
                loaded = tool.load(arguments)  # once: the hooks are shown what runs
                # Copied before anybody reads it: a hook changes nothing and uses up nothing.
                used = own_copy(tool.name, loaded) if hooks else {}
            except Wrong as wrong:
                return {"outcome": "arguments_refused", "error": str(wrong)[:500]}
            before_call(hooks, tool.name, used)
            if call.let_go or call.left() <= 0:
                return None
            rows = self._sets(call) if one["rows"] else {}
            context = ToolContext(
                call_id=call.call_id,
                run_id=one["context"]["run_id"],
                environment=one["context"]["environment"],
                person=one["context"]["person"],
            )
            if call.let_go or call.left() <= 0:
                return None

            def settle(result: object, error: BaseException | None) -> None:
                # the end is told before the hook: it changes no word of it, nor holds it up
                end = (
                    ended(call, error)
                    if error is not None
                    else {"outcome": "done", "result": result}
                )
                call.telling = ("on_error" if error is not None else "after_tool") in hooks
                call.finish(end)

            run = partial(cut_at(tool, call).call, arguments, rows, context, given=loaded)
            result = run_call(call.call_id, call.tool, hooks, tool.name, used, run, settle)
            return {"outcome": "done", "result": result}
        except BaseException as failure:
            # settled already: the end stands, and the error was said once
            return call.end if call.over.is_set() else ended(call, failure)

    def _sets(self, call: Call) -> dict[str, list[dict[str, Any]]]:
        """Fetched while the call's time runs."""
        while True:
            try:
                body = self._send(
                    "GET",
                    f"/sdk/v1/calls/{call.call_id}/rows?claim_id={call.claim_id}",
                    wait=max(call.left(), 0.1),
                    most=_MOST_ROWS,
                    headers={"Accept-Encoding": "gzip"},
                )
                return read_sets(body["sets"])
            except Refused as no:
                if no.code == "call_unknown":
                    call.drop()
                pause = no.retry_after or 1
                if call.let_go or not passes(no, True) or call.left() <= pause:
                    raise
                time.sleep(pause)

    def _watch(self, call: Call) -> None:
        """Waits for the function, to its time at most, and tells Jay how the call ended."""
        try:
            call.over.wait(max(call.left(), 0))
            if call.let_go:
                return
            end = call.end or {"outcome": "timed_out"}
            took = time.monotonic() - call.began
            level = logging.INFO if end["outcome"] == "done" else logging.WARNING
            _say(
                level,
                "jay: call %s %s: %s after %.2f s",
                call.call_id,
                call.tool,
                end["outcome"],
                took,
            )
            self._send_end(call, {"claim_id": call.claim_id, **end})
        except Exception as bug:
            _say(logging.ERROR, "jay: call %s was not told: %s", call.call_id, type(bug).__name__)
        finally:
            call.held = False

    def _send_end(self, call: Call, body: dict[str, Any]) -> None:
        """Tried again while Jay is away, past the call's own time: Jay takes an end twice."""
        until = call.deadline + END_GRACE
        while not call.let_go:
            try:
                answer = self._send(
                    "POST",
                    f"/sdk/v1/calls/{call.call_id}/end",
                    body,
                    wait=SEND_WAIT,
                )
            except JayError as no:
                left = until - time.monotonic()
                if isinstance(no, Refused) and passes(no, True):
                    asked = no.retry_after or 0
                    if asked < left:
                        time.sleep(min(max(random.uniform(0, SPREAD), asked), left))
                        continue
                said = "jay: call %s %s: its end was not sent: %s"
                _say(logging.WARNING, said, call.call_id, call.tool, no)
                return
            if answer.get("taken") is not True:
                said = "jay: call %s %s: Jay has not taken its end: too late, or stopped"
                _say(logging.WARNING, said, call.call_id, call.tool)
            return

    def _keeping(self) -> None:
        due = time.monotonic() + KEEP_EVERY
        while not self.done.wait(max(due - time.monotonic(), 0)):
            started = time.monotonic()
            due = started + KEEP_EVERY  # from start to start, however long the answer takes
            held = {(c.call_id, c.claim_id): c for c in self.calls if c.held}
            if not held:
                continue  # never for a call this machine does not have
            try:
                named = [{"call_id": call, "claim_id": claim} for call, claim in held]
                body = self._send(
                    "POST", "/sdk/v1/calls/keep", {"calls": named}, wait=KEEP_WAIT, aside=True
                )
                stop = set(body.get("stop", []))
            except Refused as no:
                # Jay's pause, cut so that it cannot reach its 10 seconds of silence
                due = started + max(KEEP_EVERY, min(no.retry_after or 0, 2 * KEEP_EVERY))
                continue
            except (JayError, TypeError):
                continue  # the claiming says what is wrong
            for (call_id, _), call in held.items():
                if call_id in stop:
                    call.drop()
