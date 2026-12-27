"""What a paired `Jay` does: its settings, the reading calls, `ask`, and `serve`."""

from __future__ import annotations

import math
import os
import re
import threading
import time
from collections.abc import Sequence
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from ._agent import Agent
    from ._agent_run import Agents
    from ._ask import Answer
    from ._client import Jay, _Line
    from ._result import Queries, Result
    from ._tool import Tool

NO_TRACK_KEY = (
    "no report key: a run is reported with its program's own key, made in Jay where the "
    "program is added; set JAY_REPORT_KEY"
)


# When the call that `serve` is running is over, by `time.monotonic`: no wait of the package
# inside it goes past that. An `asyncio` thread of its has it too; a thread of the program's not.
UNTIL: ContextVar[float] = ContextVar("jay_sdk_until", default=math.inf)


SHORT = 0.1  # a wait of this many seconds at a time: Windows hears no Ctrl-C in a longer one


class Unshown(str):
    """Words that a traceback kept with its locals does not print."""

    def __repr__(self) -> str:
        return "'...'"


class UnshownBytes(bytes):
    """The same for what is sent."""

    def __repr__(self) -> str:
        return "b'...'"


class Cut:
    """Lets another thread end a call that is going on, and each one after it."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._line: _Line | None = None

    def hold(self, line: _Line) -> None:
        with self._lock:
            self._line = line
            if self.done.is_set():
                line.cut()

    def cut(self) -> None:
        with self._lock:
            self.done.set()
            if self._line is not None:
                self._line.cut()

    def wait(self, seconds: float) -> bool:
        """Waits `seconds`, or until it is cut: True."""
        end = time.monotonic() + seconds
        while not self.done.wait(min(max(end - time.monotonic(), 0), SHORT)):
            if time.monotonic() >= end:
                return False
        return True


class Reading:
    """The reading side of `Jay`: `_query` does the work, and loads only when it is asked."""

    _base: str

    def _set_up_reading(
        self,
        key: str,
        machine: str,
        project: str | None,
        state_dir: str | os.PathLike[str] | None,
    ) -> None:
        project = (project or os.environ.get("JAY_PROJECT", "")).strip()
        if project and not re.fullmatch(r"[!-~]{1,128}", project):
            raise ValueError("project (JAY_PROJECT) is a project's slug or id")
        self._machine, self._project, self._state_dir = machine, project, state_dir
        self._listed: Queries | None = None  # the queries, as last asked for

    @property
    def agents(self) -> Agents:
        """Tasks for an agent: `jay.agents.run(...)` and `jay.agents.get(...)`."""
        from . import _agent_run

        return _agent_run.Agents(cast("Jay", self))

    def query(
        self,
        key: str,
        /,
        *,
        system: str | None = None,
        params: dict[str, Any] | None = None,
        **values: Any,
    ) -> Result:
        """Read the approved query `key` as this machine's pairing may.

        Its parameters are keywords, or go in `params` where a name is `system` or `params`.
        """
        from . import _query

        return _query.query(cast("Jay", self), key, system, params, values)

    def ask(self, question: str, *, key: str | None = None, timeout: float = 300.0) -> Answer:
        """Ask a question nobody prepared. What is read of the `Answer` waits for the run's
        end, `timeout` seconds from here in all.

        The same `key` with the same question finds the run that is there, at no cost.
        """
        from . import _ask

        question = _ask.unshown(question)
        return _ask.ask(cast("Jay", self), question, key, timeout)

    def queries(self) -> Queries:
        """The approved queries that may be read."""
        from . import _query

        return _query.queries(cast("Jay", self))


class Serving:
    """The serving side of `Jay`: `_serve` does the work, and loads only when it is asked."""

    def _set_up_serving(self) -> None:
        self._stopping = threading.Event()  # ends a `serve`, one not yet begun too
        self._stops = 0  # a followed task's serving heeds only those after it began
        self._serving = threading.Lock()

    def serve(
        self, *, tools: Sequence[Tool[..., Any]] = (), agents: Sequence[Agent[Any]] = ()
    ) -> None:
        """Offer `tools` and `agents` to Jay and run what it calls, until `stop()`, SIGTERM or
        Ctrl-C. An agent's functions are offered to the chat only if they are in `tools` too.

        It then takes no new call, finishes those it has and gives its place back.
        """
        from . import _serve

        _serve.serve(cast("Jay", self), tools, agents)

    def stop(self) -> None:
        """End `serve`, from any thread."""
        self._stops += 1
        self._stopping.set()
