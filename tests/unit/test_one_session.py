"""`track`, `query` and `serve` in one process: one copy, one session."""

import asyncio
import contextlib
import signal
import sys
import threading
import time

import pytest
from cli import until
from serving import Serving, serving

from jay_sdk import AsyncJay, Jay, _access, _session, tool
from jay_sdk.testing import FakeJay

TOKEN = "POST /sdk/v1/token"


@tool(effect="read", returns=())
def open_orders() -> int:
    """How many orders are open."""
    return len(Jay().query("open_orders").rows())


def test_a_tool_on_a_server_reads_with_the_same_copy_and_so_does_the_program_after(
    jay_side: Serving,
) -> None:
    call = jay_side.queue("open_orders")
    with serving(jay_side, [open_orders]):
        assert jay_side.ended(call) == {"outcome": "done", "result": 1}
    assert len(jay_side.stub.of(TOKEN)) == 1  # a server has one place, and one token took it
    assert len(jay_side.left) == 1
    assert len(Jay().query("open_orders").rows()) == 1  # after `serve` has given the place back
    assert len({call.body["copy"] for call in jay_side.stub.of(TOKEN)}) == 1


def test_an_asyncio_program_serves_too_and_cancelling_it_ends_it(jay_side: Serving) -> None:
    async def main() -> None:
        task = asyncio.ensure_future(AsyncJay().serve(tools=[open_orders]))
        await asyncio.to_thread(until, lambda: jay_side.declared)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(main())  # waits for the thread: it must have ended
    assert len(jay_side.left) == 1


def test_the_fake_serves_nothing_and_returns(jay_side: Serving) -> None:
    jay = FakeJay()
    jay.serve(tools=[open_orders])
    jay.stop()
    assert jay_side.stub.calls == []


def test_a_renewal_that_ends_after_leave_does_not_take_the_place_back(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch
) -> None:
    [machine] = jay_side.open_machines()
    session = _session.of(Jay())
    session.token()
    made, asked, release = _access.token, threading.Event(), threading.Event()

    def slow(*args: object) -> str:
        asked.set()
        release.wait(20)
        return made(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(_access, "token", slow)
    session._born -= 550
    session.token(aside=True)
    assert asked.wait(5)
    started = time.monotonic()
    session.leave()
    assert time.monotonic() - started < 1  # it does not wait for the renewal
    release.set()
    until(lambda: len(jay_side.left) == 2)  # the late token's place is given back
    assert not jay_side.held[machine["id"]]
    monkeypatch.setattr(_access, "token", made)
    assert session.token() and jay_side.held[machine["id"]]  # asked for again, it is taken


@pytest.mark.parametrize("given", [[], [len], [open_orders, open_orders]])
def test_the_fake_refuses_what_serve_refuses(given: list[object]) -> None:
    with pytest.raises((TypeError, ValueError)):
        FakeJay().serve(tools=given)  # type: ignore[arg-type]


def test_a_second_serve_with_the_pairing_is_refused_and_one_after_the_other_is_not(
    jay_side: Serving,
) -> None:
    with serving(jay_side, [open_orders]):
        until(lambda: jay_side.declared)
        second = pytest.raises(RuntimeError, match="one `serve` all the tools")
        with second, serving(jay_side, [open_orders]) as (_, _thread, raised):
            until(lambda: raised)
        assert jay_side.ended(jay_side.queue("open_orders"))["result"] == 1  # the first goes on
    time.sleep(0.2)  # the stand-in's last wait for the first one's asking ends
    with serving(jay_side, [open_orders]):
        assert jay_side.ended(jay_side.queue("open_orders"))["result"] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_an_asyncio_serve_puts_the_programs_sigterm_handler_back(jay_side: Serving) -> None:
    def theirs(signum: int, frame: object) -> None:
        pass

    async def main() -> None:
        jay = AsyncJay()
        task = asyncio.ensure_future(jay.serve(tools=[open_orders]))
        await asyncio.to_thread(until, lambda: jay_side.declared)
        assert signal.getsignal(signal.SIGTERM) is not theirs  # its own, for this time
        jay.stop()
        await task

    former = signal.signal(signal.SIGTERM, theirs)
    try:
        asyncio.run(main())
        assert signal.getsignal(signal.SIGTERM) is theirs
    finally:
        signal.signal(signal.SIGTERM, former)


def test_leave_between_the_tokens_reading_and_its_renewal_aside_is_seen(
    jay_side: Serving,
) -> None:
    session = _session.of(Jay())
    session.token()

    class LeftAsItIsRead(_session.Session):
        armed = True

        @property
        def _token(self) -> str:
            value: str = self.__dict__["held"]
            if self.armed:
                self.armed = False
                self.leave()
            return value

        @_token.setter
        def _token(self, value: str) -> None:
            self.__dict__["held"] = value

    session.__dict__["held"] = session.__dict__.pop("_token")
    session.__class__ = LeftAsItIsRead
    session._born -= _session._RENEW_AFTER + 10
    session.token(aside=True)
    until(lambda: len(jay_side.left) == 2)  # the one it left with, and the late one
    assert session.__dict__["held"] == ""
