"""`AsyncJay.agents`: a task's `AgentRun`, with `await`."""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any

from ._agent import Agent
from ._agent_data import Event, Figure, Question, Turn
from ._agent_run import _ENDED, AgentRun, Agents, _deadline
from ._agent_shown import shown
from ._ask import unshown
from ._async import _over
from ._conversation import Conversation, File
from ._reading import Cut, Unshown

if TYPE_CHECKING:
    from ._client import Jay


class AsyncAgentRun:
    """An `AgentRun` for `asyncio`: the same, with `await`. `output` never waits: `await
    run.wait()` first.
    """

    def __init__(self, run: AgentRun) -> None:
        self._run = run

    def __repr__(self) -> str:
        return f"Async{self._run!r}"

    async def __aenter__(self) -> AsyncAgentRun:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await _over(self._close)

    @property
    def id(self) -> str:
        return self._run.id

    @property
    def state(self) -> str:
        return self._run.state

    @property
    def waits_for(self) -> str | None:
        return self._run.waits_for

    @property
    def wait_until(self) -> datetime | None:
        return self._run.wait_until

    @property
    def held_until(self) -> datetime | None:
        return self._run.held_until

    @property
    def reason(self) -> str | None:
        return self._run.reason

    @property
    def check(self) -> str | None:
        return self._run.check

    @property
    def question(self) -> Question | None:
        return self._run.question

    @property
    def steps(self) -> int:
        return self._run.steps

    @property
    def cost_usd(self) -> Decimal:
        return self._run.cost_usd

    @property
    def figures(self) -> tuple[Figure, ...]:
        return self._run.figures

    @property
    def conversation(self) -> str | None:
        return self._run.conversation

    @property
    def anew(self) -> str | None:
        return self._run.anew

    @property
    def said_unread(self) -> int:
        return self._run.said_unread

    @property
    def files(self) -> tuple[AsyncFile, ...]:
        return tuple(AsyncFile(one) for one in self._run.files)

    async def say(self, words: str) -> None:
        """As `AgentRun.say`."""
        words = unshown(words)
        await _over(lambda cut: self._run._say(words, cut))

    @property
    def output(self) -> Any:
        self._ended()
        return self._run._output()

    @property
    def unfinished_output(self) -> Any:
        self._ended()
        return self._run._unfinished()

    async def events(
        self, *, after: int | None = None, timeout: float | None = None
    ) -> AsyncIterator[Event]:
        """As `AgentRun.events`."""
        run = self._run
        told = run._told if after is None else after
        until = _deadline(timeout)
        while True:

            def look(cut: Cut, at: int = told) -> tuple[list[Event], int, bool]:
                return run._batch(at, cut, until)

            batch, last, over = await _over(look)
            for event in batch:
                run._told = event.n
                yield event
            told = max(told, last)
            if over:
                await asyncio.to_thread(run._close)  # it may wait for a function
                return

    async def wait(self, timeout: float | None = None) -> AsyncAgentRun:
        """As `AgentRun.wait`."""
        await _over(lambda cut: self._run._wait(timeout, cut))
        return self

    async def transcript(self) -> list[Turn]:
        return await _over(self._run._transcript)

    async def stop(self) -> None:
        await _over(self._run._stop)

    async def answer(self, question: Question | str, words_or_choice: str | bool) -> bool:
        words_or_choice = unshown(words_or_choice)
        return await _over(lambda cut: self._run._answer(question, words_or_choice, cut))

    def _close(self, cut: Cut) -> None:
        self._run._close()

    def _ended(self) -> None:
        if self._run.state not in _ENDED:
            raise RuntimeError("await run.wait() first: the task has not been seen to end")


def _give_back(job: asyncio.Future[AgentRun]) -> None:
    if not job.cancelled() and job.exception() is None:
        threading.Thread(target=job.result()._close, daemon=True).start()


class AsyncFile:
    """A `File` for `asyncio`."""

    def __init__(self, file: File) -> None:
        self._file, self.name = file, file.name

    def __repr__(self) -> str:
        return f"Async{self._file!r}"

    async def save(
        self, path: str | os.PathLike[str], format: str = "pdf", lang: str | None = None
    ) -> Path:
        """As `File.save`."""
        return await _over(lambda cut: self._file._save(path, format, lang, cut))


class AsyncConversation:
    """A `Conversation` for `asyncio`."""

    def __init__(self, talk: Conversation) -> None:
        self._talk = talk

    def __repr__(self) -> str:
        return f"Async{self._talk!r}"

    @property
    def id(self) -> str | None:
        return self._talk.id

    async def run(self, task: str, *, key: str | None = None) -> AsyncAgentRun:
        """As `Conversation.run`."""
        task = Unshown(task)
        return await _begun(lambda cut: self._talk._run(task, key, cut))

    async def erase(self) -> None:
        """As `Conversation.erase`. Await the first `run` before it: beside one that has not yet
        reached its thread, it finds nothing begun.
        """
        await _over(self._talk._erase)


async def _begun(start: Callable[[Cut], AgentRun]) -> AsyncAgentRun:
    """A task that is being begun, in a thread. A cancel ends it, and what it serves."""
    cut = Cut()
    job = asyncio.ensure_future(asyncio.to_thread(lambda: shown(start(cut), cut)))
    try:
        return AsyncAgentRun(await asyncio.shield(job))
    except asyncio.CancelledError:
        cut.cut()
        job.add_done_callback(_give_back)  # what it still makes holds a serving
        raise


class AsyncAgents:
    """`jay.agents` of an `AsyncJay`."""

    def __init__(self, jay: Jay) -> None:
        self._agents = Agents(jay)

    async def run(
        self, agent: Agent[Any] | str, task: str, *, key: str | None = None
    ) -> AsyncAgentRun:
        """As `Agents.run`."""
        task = Unshown(task)
        return await _begun(lambda cut: self._agents._run(agent, task, key, cut))

    def conversation(self, agent: Agent[Any] | str, id: str | None = None) -> AsyncConversation:
        """As `Agents.conversation`."""
        return AsyncConversation(Conversation(self._agents, agent, id))

    async def get(self, run_id: str) -> AsyncAgentRun:
        """As `Agents.get`."""
        return AsyncAgentRun(await _over(lambda cut: self._agents._get(run_id, cut)))
