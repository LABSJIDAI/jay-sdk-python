"""A developer's laptop serves an agent's functions and checks while a task is followed, with
the machinery of `serve`, on a thread of its own.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING, Any

from . import _session
from ._agent import Agent
from ._call import LET_IN_LATER
from ._declare import served
from ._errors import JayError
from ._reading import SHORT, Cut
from ._serve import SEND_WAIT, _Server
from ._track import _say

if TYPE_CHECKING:
    from ._client import Jay

DECLARE_WAIT = 90.0  # Jay away longer than a release: the task is not begun

_lock = threading.Lock()  # one start or end at a time
_HOSTS: dict[_session.Session, _Host] = {}


class _Host:
    """The one serving of a pairing, for every task of this process that is followed."""

    def __init__(self, jay: Jay, agent: Agent[Any]) -> None:
        # nothing is offered to the chat: an agent's functions are its own
        self.server = _Server(jay, served([], [agent]), [], [agent])
        stops = jay._stops  # a `stop()` from before the task is not about it
        self.server.stopped = lambda: jay._stops != stops
        self.followed = 0
        self.closing = self.started = False
        self.lock = threading.Lock()  # its start and its declarations, one at a time
        self.thread = threading.Thread(target=self._run, name="jay-host", daemon=True)

    def start(self) -> None:
        self.thread.start()
        self.started = True
        deadline = time.monotonic() + DECLARE_WAIT
        while not self.server.declared.wait(0.05):
            refused = self.server.refused
            final = refused is not None and refused.code in LET_IN_LATER  # no wait changes it
            if final or not self.thread.is_alive() or time.monotonic() > deadline:
                self.end()
                raise (
                    self.server.error
                    or refused
                    or JayError("the agent could not be served", "no_answer")
                )

    def _run(self) -> None:
        try:
            with self.server.session.alone():
                self.server.run()
        except BaseException as error:
            self.server.error = error

    def add(self, agent: Agent[Any]) -> None:
        server = self.server
        if any(one is agent for one in server.agents):
            return
        before = server.tools, server.agents
        agents = [*(one for one in server.agents if one.slug != agent.slug), agent]
        server.tools, server.agents = served([], agents), agents
        try:
            server._declare(Cut())
        except BaseException:
            server.tools, server.agents = before
            raise

    def dead(self) -> bool:
        return self.started and not self.thread.is_alive()

    def end(self) -> None:
        self.server.signalled = True
        if self.started:
            self.thread.join(SEND_WAIT)


class Hosted:
    """One task's hold on the serving. Called, it lets go of it."""

    def __init__(self, session: _session.Session, host: _Host) -> None:
        self._session, self._host, self._done = session, host, False
        self._told = False

    def check(self) -> None:
        """Raises what ended the serving, where the task is followed."""
        error = self._host.server.error
        stopped = self._host.dead() and self._host.server.stopped()
        if stopped and error is None and not self._told:
            self._told = True
            _say(logging.WARNING, "jay: this process serves the task's functions no more")
        if error is not None and not self._host.thread.is_alive():
            if isinstance(error, JayError):
                raise error
            raise JayError(f"the serving ended: {type(error).__name__}", "not_served")

    def __call__(self) -> None:
        with _lock:
            if self._done:
                return
            self._done = True
            self._host.followed -= 1
            last = not self._host.followed
            if last:
                self._host.closing = True  # it stays known until its thread has ended
        if last:
            self._host.end()
            with _lock:  # one that still runs stays known, and the next task waits for it
                gone = not self._host.started or self._host.dead()
                if gone and _HOSTS.get(self._session) is self._host:
                    del _HOSTS[self._session]


def host(jay: Jay, agent: Agent[Any]) -> Hosted | None:
    """Serves `agent` until what is given back is called. None where this process serves
    nothing for it: a server's pairing, or the program's own `serve`, which has the agent.
    """
    session = _session.of(jay)
    with _session.as_jay_errors():
        pairing = _session._read_pairing(session.folder, session.address, session.name)
    if pairing.kind != "laptop":
        return None
    while True:
        with _lock:
            one = _HOSTS.get(session)
            leaving = one is not None and (one.closing or one.server._asked_to_end())
            if one is not None and (one.dead() or (leaving and not one.started)):
                one, leaving = None, False
                del _HOSTS[session]
            if one is None:
                if session._one.locked():
                    server = session.serving
                    if server and any(a.slug == agent.slug for a in server.agents):
                        return None
                    raise JayError(
                        f"agent {agent.slug} cannot be served here: this program's serve() "
                        "runs without it; add it to serve(agents=[...])",
                        "not_served",
                    )
                one = _HOSTS[session] = _Host(jay, agent)
            if not leaving:
                one.followed += 1
                break
        while one.thread.is_alive():  # it finishes what runs; no lock is held meanwhile
            one.thread.join(SHORT)
    hosted = Hosted(session, one)
    try:
        with one.lock:  # calls to Jay: the table's lock is not held over them
            if not one.started:
                one.start()
            elif one.dead() or one.server.signalled:  # the start another caller made failed
                raise (
                    one.server.error
                    or one.server.refused
                    or JayError("the agent could not be served", "no_answer")
                )
            else:
                one.add(agent)
    except BaseException:
        hosted()
        raise
    return hosted
