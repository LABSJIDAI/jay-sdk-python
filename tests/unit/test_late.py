"""A call that is late leaves no thread and no socket behind, whatever the server does."""

import logging
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
from server import KEY, Call, Reply, Stub, good

from jay_sdk import Jay, _client
from jay_sdk._disk import Disk
from jay_sdk._reading import Cut

PROGRAM = "finance__night-invoices"
MISBEHAVING = Path(__file__).parents[1] / "misbehaving.py"


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """Self-signed, for 127.0.0.1 and for the far end of a tunnel."""
    if not shutil.which("openssl"):
        pytest.skip("no openssl here")
    folder = tmp_path_factory.mktemp("tls")
    cert, key = str(folder / "cert.pem"), str(folder / "key.pem")
    command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
    command += ["-keyout", key, "-out", cert, "-subj", "/CN=127.0.0.1"]
    command += ["-addext", "subjectAltName=IP:127.0.0.1,DNS:jay.invalid"]
    command += ["-addext", "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign"]
    subprocess.run(command, check=True, capture_output=True)
    return cert, key


def _sockets() -> int:
    """How many sockets this process holds open; none are seen where there is no /dev/fd."""
    if not os.path.isdir("/dev/fd"):
        return 0
    count = 0
    for name in os.listdir("/dev/fd"):
        with suppress(OSError):  # the listing's own, closed by now
            count += stat.S_ISSOCK(os.fstat(int(name)).st_mode)
    return count


@contextmanager
def _misbehaving(mode: str, *tls: str) -> Iterator[int]:
    command = [sys.executable, str(MISBEHAVING), mode, *tls]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as server:
        assert server.stdout is not None
        try:
            yield int(server.stdout.readline())
        finally:
            server.kill()


def _runs(jay: Jay, many: int) -> None:
    def one() -> None:
        with jay.track(PROGRAM):
            pass

    threads = [threading.Thread(target=one) for _ in range(many)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def _address(
    monkeypatch: pytest.MonkeyPatch, scheme: str, mode: str, port: int, certificate: str
) -> str:
    monkeypatch.setenv("SSL_CERT_FILE", certificate)
    if not mode.startswith("tunnel-"):
        return f"{scheme}://127.0.0.1:{port}"
    for name in ("https_proxy", "HTTPS_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{port}")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    return "https://jay.invalid"


ENDLESS = [(s, m) for s in ("http", "https")
           for m in ("drip-head", "drip-body", "drip-chunk", "continue", "trailers")]  # fmt: skip
ENDLESS += [("https", "handshake"), ("https", "tunnel-drip"), ("https", "tunnel-drip-head")]


@pytest.mark.parametrize(("scheme", "mode"), ENDLESS)
def test_a_late_call_leaves_nothing_behind(
    scheme: str,
    mode: str,
    certificate: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tls = certificate if scheme == "https" and mode != "handshake" else ()
    with _misbehaving(mode, *tls) as port:
        address = _address(monkeypatch, scheme, mode, port, certificate[0])
        jay = Jay(report_key=KEY, base_url=address, timeout=0.3)
        threads, sockets = set(threading.enumerate()), _sockets()
        _runs(jay, 30)
        deadline = time.monotonic() + 1
        while (left := set(threading.enumerate()) - threads) or _sockets() > sockets:
            # a slow disk's threads end when it answers; everything of the call is gone at once
            disk = _sockets() <= sockets and all(t.name == "jay-sdk-disk" for t in left)
            left_now = f"left: {sorted(t.name for t in left)}, {_sockets()} sockets"
            assert time.monotonic() < deadline + (20 if disk else 0), left_now
            time.sleep(0.02)
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert said
    # not a certificate that was turned down, which would end a call by itself
    assert not any("SSL" in line or "Cert" in line for line in said), said[0]


@pytest.mark.parametrize(
    ("scheme", "mode"), [("http", "ok"), ("https", "ok"), ("https", "tunnel-ok")]
)
def test_the_same_server_well_behaved_is_heard(
    scheme: str,
    mode: str,
    certificate: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tls = certificate if scheme == "https" else ()
    with _misbehaving(mode, *tls) as port:
        address = _address(monkeypatch, scheme, mode, port, certificate[0])
        sockets = _sockets()
        _runs(Jay(report_key=KEY, base_url=address, timeout=5), 3)
        deadline = time.monotonic() + 1
        while _sockets() > sockets:
            assert time.monotonic() < deadline, "a socket is left"
            time.sleep(0.02)
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_a_connection_made_after_the_wait_carries_nothing(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = socket.create_connection

    def slow(*args: Any, **kwargs: Any) -> socket.socket:
        time.sleep(0.5)
        return real(*args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", slow)
    with Jay(report_key=KEY, base_url=stub.url, timeout=0.2).track(PROGRAM):
        pass
    for thread in threading.enumerate():
        if thread.name == "jay-sdk":
            thread.join(2)
            assert not thread.is_alive()
    time.sleep(0.2)
    assert stub.calls == []


def test_a_cut_ends_the_wait_though_the_thread_is_still_there(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on Windows, where a cut line does not wake whoever reads from it."""
    release = threading.Event()

    def stuck(*args: object) -> None:
        release.wait(20)

    monkeypatch.setattr(_client, "_exchange", stuck)
    cut = Cut()
    threading.Timer(0.2, cut.cut).start()
    before = time.monotonic()
    how: Any = {"method": "GET", "body": None, "headers": {}, "bearer": None, "direct": True}
    answer = _client.call(stub.url, wait=20, secrets=(), cut=cut, **how)
    assert time.monotonic() - before < 5 and answer.status == 0
    release.set()


def test_a_report_that_cannot_be_written_as_json_is_an_answer_not_an_error(stub: Stub) -> None:
    answer = Jay(report_key=KEY, base_url=stub.url)._post("/x", {"cost": object()})
    assert (answer.status, answer.why) == (0, "TypeError")
    assert stub.calls == []


def test_a_python_without_ssl_still_takes_the_package(stub: Stub) -> None:
    code = (
        "import sys\n"
        "sys.modules['ssl'] = None\n"
        "from jay_sdk import Jay\n"
        f"with Jay(report_key={KEY!r}, base_url={stub.url!r}, timeout=5).track({PROGRAM!r}):\n"
        "    pass\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=30)
    assert (done.returncode, done.stderr) == (0, b"")
    assert [c.kind for c in stub.calls] == ["start", "end"]


_DEFAULT_SIGPIPE = """
import signal, sys
from jay_sdk import Jay
signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # as in a tool that is piped into `head`
mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
jay = Jay(report_key=sys.argv[1], base_url=sys.argv[2], timeout=0.2)
for _ in range(3):
    with jay.track("a__b"):
        pass
assert signal.getsignal(signal.SIGPIPE) == signal.SIG_DFL
assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == mask
print("alive")
"""


@pytest.mark.skipif(not hasattr(signal, "SIGPIPE"), reason="no SIGPIPE here")
@pytest.mark.parametrize("mode", ["silent", "handshake", "tunnel-silent"])
def test_a_call_cut_off_during_tls_never_ends_the_process(mode: str) -> None:
    with _misbehaving(mode) as port:
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("https_proxy", "no_proxy")}
        base = f"https://127.0.0.1:{port}"
        if mode.startswith("tunnel-"):
            env["https_proxy"], base = f"http://127.0.0.1:{port}", "https://jay.invalid"
        command = [sys.executable, "-c", _DEFAULT_SIGPIPE, KEY, base]
        done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
    assert (done.returncode, done.stdout.strip()) == (0, "alive"), done.stderr[-500:]


class _Interrupted(BaseException):
    pass


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="no alarm here")
def test_an_exception_during_the_wait_still_cuts_the_call() -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return

    def alarm(*_: object) -> None:
        raise _Interrupted

    before = signal.signal(signal.SIGALRM, alarm)
    try:
        with _misbehaving("drip-head") as port:
            jay = Jay(report_key=KEY, base_url=f"http://127.0.0.1:{port}", timeout=30)
            sockets = _sockets()
            signal.setitimer(signal.ITIMER_REAL, 0.3)
            with pytest.raises(_Interrupted), jay.track(PROGRAM):
                pytest.fail("the body ran")
            # sockets, not threads: up to 3.12 an interrupted `join` calls its thread ended
            deadline = time.monotonic() + 1
            while _sockets() > sockets:
                assert time.monotonic() < deadline, "the call was left behind"
                time.sleep(0.02)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


# XNU signals the whole process, not the writing thread.
def test_on_macos_the_socket_itself_is_told_to_raise_no_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[tuple[int, int, int]] = []

    class Socket:
        def setsockopt(self, *option: int) -> None:
            told.append((option[0], option[1], option[2]))

        def dup(self) -> "Socket":
            return self

    monkeypatch.setattr(sys, "platform", "darwin")
    _client._Line().hold(Socket())  # type: ignore[arg-type]
    assert told == [(socket.SOL_SOCKET, 0x1022, 1)]


class _Limit(Exception):
    """A time limit of the program's own, raised from its alarm: an ordinary `Exception`."""


@contextmanager
def _own_limit() -> Iterator[list[BaseException]]:
    """What the alarm raised, once it has rung. `signal.setitimer` sets it."""
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    rang: list[BaseException] = []

    def alarm(*_: object) -> None:
        rang.append(_Limit())
        raise rang[-1]

    before = signal.signal(signal.SIGALRM, alarm)
    try:
        yield rang
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def _silent_at_the_end(call: Call) -> Reply:
    return good(call) if call.kind == "start" else Reply(silent=True)


alarms = pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="no alarm here")


@alarms
def test_a_time_limit_while_entering_reaches_the_program(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    stub.reply = lambda call: Reply(silent=True)
    jay = Jay(report_key=KEY, base_url=stub.url, timeout=30)
    with _own_limit() as rang, pytest.raises(_Limit) as caught:
        signal.setitimer(signal.ITIMER_REAL, 0.3)
        with jay.track(PROGRAM):
            pytest.fail("the body ran")
    assert caught.value is rang[0]
    assert "internal_error" not in caplog.text


@alarms
@pytest.mark.parametrize("failed", [False, True])
def test_a_time_limit_while_leaving_reaches_the_program(
    stub: Stub, caplog: pytest.LogCaptureFixture, failed: bool
) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    stub.reply = _silent_at_the_end
    jay = Jay(report_key=KEY, base_url=stub.url, timeout=30)
    own = KeyError("the work's")
    with _own_limit() as rang, pytest.raises(_Limit) as caught, jay.track(PROGRAM):
        signal.setitimer(signal.ITIMER_REAL, 0.3)
        if failed:
            raise own
    assert caught.value is rang[0]
    assert caught.value.__context__ is (own if failed else None)
    assert "internal_error" not in caplog.text


@alarms
def test_a_time_limit_while_waiting_for_the_disk_reaches_the_program(
    stub: Stub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    release = threading.Event()
    monkeypatch.setattr(Disk, "_there", lambda self, make: release.wait(30))
    jay = Jay(report_key=KEY, base_url=stub.url)
    try:
        with _own_limit() as rang, pytest.raises(_Limit) as caught:
            signal.setitimer(signal.ITIMER_REAL, 0.3)
            with jay.track(PROGRAM):
                pytest.fail("the body ran")
        assert caught.value is rang[0]
        assert "internal_error" not in caplog.text
    finally:
        release.set()


def test_a_machine_with_no_thread_left_does_not_stop_the_work(
    stub: Stub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    jay = Jay(report_key=KEY, base_url=stub.url)

    def none_left(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    done = []
    monkeypatch.setattr(threading.Thread, "start", none_left)
    with jay.track(PROGRAM):
        done.append(1)
    assert done == [1] and "internal_error" in caplog.text
