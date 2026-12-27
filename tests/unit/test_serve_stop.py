"""How `serve` ends: by a signal or `stop()`, with its calls finished and its place given back."""

import asyncio
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from cli import until
from issuer import Issuer
from server import Stub
from serving import Serving, server_pairing, serving

from jay_sdk import AsyncJay, tool

_PROGRAM = """
import os, signal, sys, time
from jay_sdk import Jay, _serve, tool

signal.signal(signal.SIGINT, signal.default_int_handler)
_serve.KEEP_EVERY = 0.05

@tool(effect="read", returns=())
def slow() -> str:
    "Ends when the test says."
    while not os.path.exists(sys.argv[1]):
        time.sleep(0.02)
    return "finished"

Jay().serve(tools=[slow])
print("left")
"""


_ASYNC = _PROGRAM.replace(
    "Jay().serve(tools=[slow])", "asyncio.run(AsyncJay().serve(tools=[slow]))"
).replace("from jay_sdk import Jay, ", "import asyncio\nfrom jay_sdk import AsyncJay, ")


@pytest.fixture
def jay_side(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Serving:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    roof = Serving(stub, issuer)
    server_pairing(roof)
    return roof


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
@pytest.mark.parametrize(
    "sent, program",
    [(signal.SIGTERM, _PROGRAM), (signal.SIGINT, _PROGRAM), (signal.SIGTERM, _ASYNC)],
    ids=["sigterm", "sigint", "asyncio-sigterm"],
)
def test_a_stop_signal_takes_no_new_call_finishes_those_it_has_and_gives_its_place_back(
    jay_side: Serving, sent: signal.Signals, program: str, tmp_path: Path
) -> None:
    call = jay_side.queue("slow")
    finish = tmp_path / "finish"
    process = subprocess.Popen(
        [sys.executable, "-c", program, str(finish)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        until(lambda: [call] in jay_side.kept)  # it is at work
        process.send_signal(sent)
        time.sleep(0.5)  # the signal is heard within a tenth of a second
        jay_side.queue("slow")
        kept = len(jay_side.kept)
        until(lambda: len(jay_side.kept) > kept)  # still at work, and still saying so
        finish.touch()
        out, err = process.communicate(timeout=20)
    finally:
        process.kill()
    assert (process.returncode, out) == (0, "left\n"), err
    assert jay_side.ended(call)["result"] == "finished"
    assert len(jay_side.given) == 1 and len(jay_side.queued) == 1
    assert len(jay_side.left) == 1


def test_stop_from_another_thread_cuts_the_wait_for_work(jay_side: Serving) -> None:
    from server import Reply

    release = threading.Event()

    @tool(effect="read", returns=())
    def wait() -> str:
        """Waits."""
        release.wait(20)
        return "finished"

    call = jay_side.queue("wait")
    with serving(jay_side, [wait]) as (jay, thread, _):
        until(lambda: jay_side.given)
        jay_side.instead["claim"] = [Reply(silent=True)]  # a poll that would last 25 seconds
        until(lambda: not jay_side.instead["claim"])
        jay.stop()
        thread.join(0.3)
        assert thread.is_alive()  # its call is not finished
        release.set()
        thread.join(10)
        assert not thread.is_alive()
    assert jay_side.ended(call)["result"] == "finished"
    assert len(jay_side.left) == 1


_ANOTHER_THREAD = """
def shoot():
    while not os.path.exists(sys.argv[2]):
        time.sleep(0.02)
    signal.pthread_kill(threading.get_ident(), signal.SIGTERM)

threading.Thread(target=shoot, daemon=True).start()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_an_asyncio_serve_ends_when_another_thread_is_given_sigterm(
    jay_side: Serving, tmp_path: Path
) -> None:
    program = _ASYNC.replace("asyncio.run(", f"{_ANOTHER_THREAD}\nasyncio.run(")
    program = program.replace("import asyncio\n", "import asyncio, threading\n")
    shoot = tmp_path / "shoot"
    process = subprocess.Popen(
        [sys.executable, "-c", program, str(tmp_path / "finish"), str(shoot)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        until(lambda: jay_side.declared)
        time.sleep(0.3)  # the loop is waiting for nothing but `serve`
        shoot.touch()
        out, _ = process.communicate(timeout=10)
    finally:
        process.kill()
    assert (process.returncode, out) == (0, "left\n")


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_the_programs_own_sigterm_handler_is_called_too_and_put_back(jay_side: Serving) -> None:
    heard: list[int] = []

    def mine(signum: int, frame: object) -> None:
        heard.append(signum)

    async def main() -> None:
        task = asyncio.ensure_future(AsyncJay().serve(tools=[ping]))
        await asyncio.to_thread(until, lambda: jay_side.declared)
        signal.raise_signal(signal.SIGTERM)
        await asyncio.wait_for(task, 10)

    former = signal.signal(signal.SIGTERM, mine)
    try:
        asyncio.run(main())
        assert heard == [signal.SIGTERM] and signal.getsignal(signal.SIGTERM) is mine
    finally:
        signal.signal(signal.SIGTERM, former)


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_a_handler_the_program_set_meanwhile_is_left_standing(jay_side: Serving) -> None:
    def later(signum: int, frame: object) -> None:
        pass

    async def main() -> None:
        jay = AsyncJay()
        task = asyncio.ensure_future(jay.serve(tools=[ping]))
        await asyncio.to_thread(until, lambda: jay_side.declared)
        signal.signal(signal.SIGTERM, later)
        jay.stop()
        await asyncio.wait_for(task, 10)

    former = signal.getsignal(signal.SIGTERM)
    try:
        asyncio.run(main())
        assert signal.getsignal(signal.SIGTERM) is later
    finally:
        signal.signal(signal.SIGTERM, former)


@tool(effect="read", returns=())
def ping() -> str:
    """Answers."""
    return "pong"
