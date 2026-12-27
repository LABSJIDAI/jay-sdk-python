"""`AsyncJay`: the calls of `Jay`, each run in a thread so that the event loop goes on."""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator, Callable, Generator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING, Any, TypeVar, overload

from ._client import Jay
from ._errors import JayError, Refused, RunFailed
from ._reading import Cut
from ._track import Run

if TYPE_CHECKING:
    from ._agent import Agent
    from ._agent_async import AsyncAgents
    from ._ask import Answer, Step
    from ._result import Queries, Result
    from ._tool import Tool

_T = TypeVar("_T")
_K = TypeVar("_K")


async def _over(work: Callable[[Cut], _T]) -> _T:
    """`work` in a thread; a task that is cancelled cuts the line it is waiting on."""
    import asyncio  # not at import: a program without it pays nothing

    cut = Cut()
    try:
        return await asyncio.to_thread(work, cut)
    except asyncio.CancelledError:
        cut.cut()
        raise


class AsyncAnswer:
    """What `AsyncJay.ask` gives. `await` it: it comes back as itself, its run ended, and then
    `answer` and `unverified_answer` never wait.

    The question is sent at the first `await`, of it or of `rows` or `progress`.
    """

    def __init__(self, jay: Jay, question: str, key: str | None, timeout: float) -> None:
        import asyncio

        from . import _ask

        # the key is made here, so that an `await` after a cancelled one finds the same run
        key = uuid.uuid4().hex if key is None else key
        self._asked = (_ask.unshown(question), key, timeout)
        self._jay = jay
        self._answer: Answer | None = None
        self._starting = asyncio.Lock()  # two first awaits send one start
        self._begun = self._cancelled = False

    def __repr__(self) -> str:
        return f"AsyncAnswer({self._answer!r})" if self._answer else "AsyncAnswer()"

    def __await__(self) -> Generator[Any, None, AsyncAnswer]:
        return self._ended().__await__()

    @property
    def answer(self) -> str:
        """As `Answer.answer`, of an awaited one."""
        return self._awaited().answer

    @property
    def unverified_answer(self) -> str:
        """As `Answer.unverified_answer`, of an awaited one."""
        return self._awaited().unverified_answer

    async def progress(self) -> AsyncIterator[Step]:
        """As `Answer.progress`."""
        answer = await self._started()
        told = 0
        while True:
            for step in answer._after(told):
                told = step.number
                yield step
            if answer._run.ended:
                return
            await _over(answer._poll)

    @overload
    async def rows(self, *, set: int | None = None, part: bool = False) -> list[dict[str, Any]]: ...
    @overload
    async def rows(
        self, kind: type[_K], *, set: int | None = None, part: bool = False
    ) -> list[_K]: ...
    async def rows(
        self, kind: type[Any] = dict, *, set: int | None = None, part: bool = False
    ) -> list[Any]:
        """As `Answer.rows`."""
        answer = (await self._ended())._awaited()
        return await _over(lambda cut: answer._rows(kind, set, part, cut))

    async def cancel(self) -> None:
        """As `Answer.cancel`. One that was never sent is not sent."""
        async with self._starting:  # a start on its way has ended first
            if not self._begun:
                self._cancelled = True
                return
        answer = await self._started()
        await _over(answer._cancel)

    def _awaited(self) -> Answer:
        if self._answer is None or not self._answer._run.ended:
            raise RuntimeError("await it first: the run has not been seen to end")
        return self._answer

    async def _started(self) -> Answer:
        from . import _ask

        async with self._starting:
            if self._cancelled:
                raise RunFailed("cancelled before it was sent", "cancelled")
            if self._answer is None:
                self._begun = True
                try:
                    self._answer = await _over(lambda cut: _ask.ask(self._jay, *self._asked, cut))
                except JayError as no:
                    # an unusable 202 may have begun a run
                    if isinstance(no, Refused) and (400 <= no.status < 500 or no.code == "held"):
                        self._begun = False  # Jay's own no: there is no run to cancel
                    raise
        return self._answer

    async def _ended(self) -> AsyncAnswer:
        answer = await self._started()
        while not answer._run.ended:
            await _over(answer._poll)
        return self


class AsyncJay:
    """A `Jay` for an `asyncio` program. It takes what `Jay` takes."""

    def __init__(self, **settings: Any) -> None:
        self._jay = Jay(**settings)

    def __repr__(self) -> str:
        return f"Async{self._jay!r}"

    @property
    def agents(self) -> AsyncAgents:
        """As `Jay.agents`, with `await`."""
        from . import _agent_async

        return _agent_async.AsyncAgents(self._jay)

    async def query(
        self,
        key: str,
        /,
        *,
        system: str | None = None,
        params: dict[str, Any] | None = None,
        **values: Any,
    ) -> Result:
        """The same read as `Jay.query`."""
        from . import _query

        return await _over(lambda cut: _query.query(self._jay, key, system, params, values, cut))

    def ask(self, question: str, *, key: str | None = None, timeout: float = 300.0) -> AsyncAnswer:
        """As `Jay.ask`; `await` what it gives. A cancelled `await` leaves the run."""
        return AsyncAnswer(self._jay, question, key, timeout)

    async def queries(self) -> Queries:
        """The same list as `Jay.queries`."""
        from . import _query

        return await _over(lambda cut: _query.queries(self._jay, cut))

    async def serve(
        self, *, tools: Sequence[Tool[..., Any]] = (), agents: Sequence[Agent[Any]] = ()
    ) -> None:
        """The same as `Jay.serve`, in a thread of its own; a cancelled task ends it as `stop`
        does, and so does SIGTERM, but not on Windows or in a loop outside the main thread.
        An `async def` tool runs on a loop of its own, so a pool made on the program's loop
        does not work inside a tool.
        """
        import asyncio
        import signal
        import threading

        loop, former = asyncio.get_running_loop(), None

        def heard(signum: int, frame: Any) -> None:
            loop.call_soon_threadsafe(self._jay.stop)
            if callable(former):  # the program's own, which ours stands in front of
                former(signum, frame)

        # Not `loop.add_signal_handler`: it cannot put back what was there before.
        if sys.platform != "win32" and threading.current_thread() is threading.main_thread():
            former = signal.signal(signal.SIGTERM, heard)
        work = asyncio.ensure_future(asyncio.to_thread(self._jay.serve, tools=tools, agents=agents))
        try:
            while not work.done():  # a signal that another thread was given wakes nobody
                await asyncio.wait([work], timeout=0.1)
            work.result()
        except asyncio.CancelledError:
            work.cancel()
            self._jay.stop()
            raise
        finally:
            if signal.getsignal(signal.SIGTERM) is heard:
                signal.signal(signal.SIGTERM, signal.SIG_DFL if former is None else former)

    def stop(self) -> None:
        """End `serve`."""
        self._jay.stop()

    def track(self, program: str, *, run_id: str | None = None) -> AbstractAsyncContextManager[Run]:
        """The same report as `Jay.track`, with `async with`."""
        return _tracked(self._jay, program, run_id)


@asynccontextmanager
async def _tracked(jay: Jay, program: str, run_id: str | None) -> AsyncIterator[Run]:
    import asyncio

    block = jay.track(program, run_id=run_id)
    entering = asyncio.ensure_future(asyncio.to_thread(block.__enter__))
    try:
        run = await asyncio.shield(entering)
    except asyncio.CancelledError as cancelled:
        # The start is on its way, so the run is there to be ended.
        await asyncio.wait([entering])
        if entering.exception() is None:
            await asyncio.to_thread(block.__exit__, type(cancelled), cancelled, None)
        raise
    try:
        yield run
    except BaseException as failure:
        await asyncio.to_thread(block.__exit__, type(failure), failure, failure.__traceback__)
        raise
    await asyncio.to_thread(block.__exit__, None, None, None)
