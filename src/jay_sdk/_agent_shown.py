"""Under `jay dev` a task is followed as it is begun: each step is shown, and what the agent
asks is asked of the developer in the terminal. A program that `jay dev` starts again goes on
with the task it had (`take_dev_key`).
"""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import TYPE_CHECKING, Any

from ._agent_result import OPEN_IT
from ._errors import Refused
from ._reading import Cut

if TYPE_CHECKING:
    from ._agent import Agent
    from ._agent_data import Question
    from ._agent_run import AgentRun


_handed: set[str] = set()  # the dev keys this process has sent
_handing = threading.Lock()


def take_dev_key(dev: str, agent: Agent[Any] | str, task: str) -> str:
    """Under `jay dev`, the first key of these words that this process has not sent: two calls
    are two tasks, and a program that is started again finds them in the same order.
    """
    count = 0
    while True:
        key = _dev_key(dev, agent, task, count)
        with _handing:
            if key not in _handed:
                _handed.add(key)
                return key
        count += 1


def give_back(key: str) -> None:
    """The start under `key` failed: the next call sends it again."""
    with _handing:
        _handed.discard(key)


def _dev_key(dev: str, agent: Agent[Any] | str, task: str, count: int) -> str:
    """The same `jay dev`, the same declaration as Jay is told it (a function's body is not in
    it) and the same words make the same key.
    """
    from hashlib import sha256  # not at import: a program outside `jay dev` pays nothing

    declared = agent if isinstance(agent, str) else agent.definition()
    if isinstance(declared, dict):
        declared.pop("title", None)
        for function in declared["functions"]:
            function.pop("title", None)  # a new title is no new version
    said = json.dumps([dev, declared, str(task), count], sort_keys=True).encode()
    return "dev-" + sha256(said).hexdigest()[:60]


def shown(run: AgentRun, cut: Cut | None = None) -> AgentRun:
    if not os.environ.get("JAY_DEV_PID"):
        return run
    cut = cut or Cut()
    _say(f"task {run.id}" + (" goes on" if run._goes_on else ""))
    try:
        _follow(run, cut)
        ended = " ".join(filter(None, (run.state, run.reason, run.check)))
        _say(f"the task {run.id} is {ended}")
        if run.reason == "closed_kinds":
            _say(OPEN_IT)
        _say(f"it cost {run.cost_usd} USD")
    except KeyboardInterrupt:
        _say(f'the task still waits in Jay; stop it with Jay().agents.get("{run.id}").stop()')
        raise
    except BaseException:
        if cut.done.is_set():  # the program's `run()` was cancelled
            run._close()
        raise
    return run


def _follow(run: AgentRun, cut: Cut) -> None:
    asked: set[str] = set()
    told, over, anew = 0, False, False
    while not over:
        batch, last, over = run._batch(told, cut)
        for event in batch:
            _say(f"{event.kind} {event.name or ''}".rstrip())
            question = run.question
            if event.kind == "waits" and question and question.id not in asked:
                asked.add(question.id)
                _ask(run, question, cut)
        if run.anew and not anew:
            anew = True
            _say(f"the task began anew: {run.anew}")
        told = max(told, last)
        if cut.done.is_set():
            run._close()
            return
    run._close()


def _ask(run: AgentRun, question: Question, cut: Cut) -> None:
    ident, choices = question.id, question.choices
    _say(question.text)
    if question.why:
        _say(f"why: {question.why}")
    if choices:
        _say("one of: " + " | ".join(choices))
    while True:
        if not (sys.stdin and sys.stdin.isatty()):
            _say("no terminal to ask at; answer it in Jay")
            return
        print("> ", end="", file=sys.stderr, flush=True)
        words = _line(cut)
        if not words:  # the input has ended, or the run was cancelled
            return
        if not words.strip():
            continue
        try:
            if not run.answer(ident, words.strip()):
                _say("not taken: it was answered already, or its time is over")
            return
        except (Refused, ValueError) as no:
            _say(str(no))
            if getattr(no, "code", "") not in ("not_a_choice", "bad_argument"):
                return


def _line(cut: Cut) -> str:
    """A typed line. It lets go of the terminal when `cut` fires (not on Windows)."""
    import select  # not at import: a program outside `jay dev` pays nothing

    while not cut.done.is_set():
        try:
            if os.name != "nt" and not select.select([sys.stdin.fileno()], [], [], 0.2)[0]:
                continue
        except (OSError, ValueError):  # no file under it
            pass
        return sys.stdin.readline()
    return ""


def _say(words: str) -> None:
    safe = "".join(one if one.isprintable() else "?" for one in words)  # nothing moves the cursor
    print(f"jay dev: {safe}", file=sys.stderr, flush=True)
