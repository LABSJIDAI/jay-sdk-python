"""One call of `serve`: its state, how it is cut at its time, and what may be said of its end."""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import _tool
from ._agent import SLUG, Agent, TryAgain
from ._errors import Refused, ToolError
from ._tool import MAX_NAME
from ._track import _say


@dataclass
class Call:
    """One call this machine was given."""

    call_id: str
    claim_id: str
    tool: str  # for the log
    began: float
    deadline: float  # by this machine's steady clock, which a sleep does not move
    function: threading.Thread | None = None  # takes a place while it lives
    over: threading.Event = field(default_factory=threading.Event)
    end: dict[str, Any] | None = None  # what to send; None: it did not come in time
    held: bool = True  # in the sign of life
    let_go: bool = False  # nobody waits for it: nothing is sent
    telling: bool = False  # a hook runs after the end: a stop waits for it

    def left(self) -> float:
        return self.deadline - time.monotonic()

    def finish(self, end: dict[str, Any] | None) -> None:
        """The first end stands, and one that comes after the call's time was told as timed
        out.
        """
        if not self.over.is_set():
            if self.left() > 0:
                self.end = end
            self.over.set()

    def drop(self) -> None:
        self.let_go, self.held = True, False
        self.over.set()


# what ends by itself or by a press in Jay
LET_IN_LATER = ("stopped", "licence_ended", "sdk_off", "limited_reach")


def labelled(name: str, agent: object) -> str:
    """A function for the log, with the agent that calls it where one does."""
    if isinstance(agent, str) and len(agent) <= MAX_NAME and SLUG.fullmatch(agent):
        return f"{name} of agent {agent}"
    return name


def passes(no: Refused, served: bool) -> bool:
    """Whether the same asking may work later. `served`: Jay has taken this program's tools."""
    if no.status in (0, 408, 429) or no.status >= 500 or no.code == "another_copy":
        return True
    # Without a code of Jay's it is not Jay's no, but a proxy's page. At the very start it is
    # told aloud: the address may be wrong.
    return no.code == "bad_answer" and served


def orphaned(dev: str) -> bool:
    """Whether the `jay dev` that started this program is gone: killed, it could not stop it."""
    # shortcut: not on Windows, where asking after a process signals it.
    if sys.platform == "win32" or not dev.isdigit():
        return False
    try:
        os.kill(int(dev), 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def cut_at(tool: _tool.Tool[..., Any], call: Call) -> _tool.Tool[..., Any]:
    """An `async def` can be ended at its time, and then gives its place back."""

    def made(function: Callable[..., Any]) -> Callable[..., Any]:
        if not inspect.iscoroutinefunction(function):
            return function

        async def cut(*args: Any, **given: Any) -> Any:
            return await asyncio.wait_for(function(*args, **given), call.left())

        return cut

    return tool.around(made)


def where(failure: BaseException) -> str:
    """The error's class and where it was raised: never its words, which may hold a value."""
    name = type(failure).__name__
    frames = traceback.extract_tb(failure.__traceback__)
    if isinstance(failure, TypeError) and frames and frames[-1].filename == _tool.__file__:
        return f"{name}: the result is not what the tool declared (FakeJay.call says where)"
    # shortcut: the last five frames; an error's causes are not followed.
    return f"{name} at " + " < ".join(f"{f.filename}:{f.lineno}" for f in reversed(frames[-5:]))


def checked(call: Call, agent: Agent[Any], one: dict[str, Any]) -> dict[str, Any] | None:
    """A check of an agent's result: it holds, sends the agent back, or has failed."""
    if call.let_go or call.left() <= 0:
        return None
    try:
        live = one["context"]["environment"] == "live"
        given = one["arguments"]
        agent._checked(call.tool, given["output"], given.get("work"), live)
    except TryAgain as again:
        return {"outcome": "failed", "error": again.words}
    except BaseException as failure:
        return failed(call, failure)
    return {"outcome": "done"}


def before_call(hooks: dict[str, Callable[..., object]], tool: str, used: dict[str, Any]) -> None:
    """`before_tool`, on a copy of its own: it raises to hold the call, and an answer is no
    yes. `serve` and `FakeJay` run the hooks here and in `run_call`.
    """
    before = hooks.get("before_tool")
    if before and before(tool, copy.deepcopy(used)) is not None:
        raise TypeError("before_tool returns nothing")


def run_call(
    call_id: str,
    label: str,
    hooks: dict[str, Callable[..., object]],
    tool: str,
    used: dict[str, Any],
    run: Callable[[], object],
    settle: Callable[[object, BaseException | None], None] = lambda result, error: None,
) -> object:
    """`run()`, then `after_tool` or `on_error`, each on copies of its own. `settle` is told how
    it went before the hook is, so that no hook changes the call's end or holds it up.
    """
    try:
        result = run()
    except BaseException as error:
        settle(None, error)
        if hook := hooks.get("on_error"):
            _aside(call_id, label, "on_error", hook, tool, copy.deepcopy(used), error)
        raise
    if hook := hooks.get("after_tool"):
        given = copy.deepcopy((used, result))
        settle(result, None)
        _aside(call_id, label, "after_tool", hook, tool, *given)
    return result


def _aside(
    call_id: str, label: str, kind: str, hook: Callable[..., object], *given: object
) -> None:
    """Whatever it does, the call's end stands."""
    try:
        if hook(*given) is not None:
            _say(logging.ERROR, "jay: call %s %s: %s returns nothing", call_id, label, kind)
    except BaseException as failure:
        said = "jay: call %s %s: %s failed: %s"
        _say(logging.ERROR, said, call_id, label, kind, where(failure))


def ended(call: Call, failure: BaseException) -> dict[str, Any]:
    """How a call ends that raised: `ToolError`'s words go to the agent, no other error's."""
    if isinstance(failure, ToolError):
        return {"outcome": "failed", "error": failure.words}
    return failed(call, failure)


def failed(call: Call, failure: BaseException) -> dict[str, Any]:
    """Jay hears only that it failed; the company's own log has the class and the line."""
    if call.left() > 0 and not call.let_go:
        _say(logging.ERROR, "jay: call %s %s: %s", call.call_id, call.tool, where(failure))
    return {"outcome": "failed"}
