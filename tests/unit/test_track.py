import asyncio
import copy
import gc
import logging
import os
import pickle
import socket
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext
from typing import Any

import pytest
from server import KEY, Call, Reply, Stub, good, refusal
from test_ask_waiting import locals_of

import jay_sdk
from jay_sdk import Jay, JayError, Stopped, _client, _track
from jay_sdk.testing import FakeJay

PROGRAM = "finance__night-invoices"


def make(stub: Stub, **options: Any) -> Jay:
    return Jay(report_key=KEY, base_url=stub.url, **options)


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def stops(call: Call) -> Reply:
    if call.kind == "start":
        return Reply(body={"run_id": call.run_id, "stopped": True})
    return good(call)


def test_the_work_runs_and_is_reported(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    done = []
    with make(stub).track(PROGRAM) as run:
        done.append(1)
        run.note("first")
        run.note("42 invoices sent")
        run.cost(usd="0.40")
        run.cost(usd=Decimal("0.02"))
    assert done == [1]
    start, end = stub.calls
    assert (start.kind, end.kind) == ("start", "end")
    assert start.program == end.program == PROGRAM
    assert start.run_id == end.run_id == run.id
    assert uuid.UUID(run.id)
    assert end.body["outcome"] == "succeeded"
    assert end.body["told"] == {"note": "42 invoices sent", "cost_usd": "0.42"}
    assert end.body["started_at"] == start.body["started_at"]
    assert end.body["ended_at"] >= end.body["started_at"]
    assert start.body["started_at"].endswith("+00:00")
    assert warnings(caplog) == []


def test_nothing_told_sends_nothing_told(stub: Stub) -> None:
    with make(stub).track(PROGRAM):
        pass
    assert "told" not in stub.of("end")[0].body


def test_an_error_in_the_work_is_told_and_raised_untouched(stub: Stub) -> None:
    error = KeyError("customer zq4711")  # no id and no time holds a z or a q
    where = []

    def work() -> None:
        where.append(sys._getframe().f_lineno + 1)
        raise error

    with pytest.raises(KeyError) as caught, make(stub).track(PROGRAM):
        work()
    assert caught.value is error
    assert error.__context__ is None and error.__cause__ is None
    assert traceback.extract_tb(error.__traceback__)[-1].lineno == where[0]
    assert stub.of("end")[0].body["outcome"] == "failed"
    assert all(b"zq4711" not in call.raw and "zq4711" not in call.path for call in stub.calls)


@pytest.mark.parametrize(
    ("raised", "outcome"),
    [
        (SystemExit(), "succeeded"),
        (SystemExit(0), "succeeded"),
        (SystemExit(3), "failed"),
        (SystemExit("broken"), "failed"),
        (SystemExit(0.0), "failed"),
        (KeyboardInterrupt(), "failed"),
        (Stopped("an inner program was asked to stop"), "stopped"),
    ],
)
def test_how_the_work_left_is_the_outcome(stub: Stub, raised: BaseException, outcome: str) -> None:
    with pytest.raises(type(raised)) as caught, make(stub).track(PROGRAM):
        raise raised
    assert caught.value is raised
    assert stub.of("end")[0].body["outcome"] == outcome


def _timed(jay: Jay) -> tuple[float, float]:
    began = time.monotonic()
    with jay.track(PROGRAM):
        started = time.monotonic() - began
    return started, time.monotonic() - began


def test_jay_down_costs_two_seconds_at_most(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    stub.reply = lambda call: Reply(silent=True)
    started, whole = _timed(make(stub))
    assert 1.9 < started < 2.5 and whole < 5
    assert len(warnings(caplog)) == 1 and "no_answer" in warnings(caplog)[0]
    assert "no answer in time" in warnings(caplog)[0]


def test_a_name_that_does_not_resolve(caplog: pytest.LogCaptureFixture) -> None:
    started, _ = _timed(Jay(report_key=KEY, base_url="https://jay.invalid"))
    assert started < 2.5
    assert "no_answer" in warnings(caplog)[0]


def test_a_name_look_up_that_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def hang(*args: object, **kwargs: object) -> None:
        release.wait(30)
        raise OSError

    monkeypatch.setattr(socket, "getaddrinfo", hang)
    try:
        started, whole = _timed(Jay(report_key=KEY, base_url="https://jay.invalid", timeout=0.3))
        # well under the two seconds of no `timeout`, with room for a slow machine
        assert started < 1.5 and whole < 3
    finally:
        release.set()


@pytest.mark.parametrize("error", [TimeoutError, socket.timeout])  # two classes on 3.10
def test_a_call_that_times_out_by_itself_says_so(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
) -> None:
    def late(*args: object, **kwargs: object) -> None:
        raise error("timed out")

    monkeypatch.setattr(socket, "getaddrinfo", late)
    with Jay(report_key=KEY, base_url="https://jay.invalid").track(PROGRAM):
        pass
    assert "no answer in time" in warnings(caplog)[0]


def test_an_answer_one_byte_at_a_time(stub: Stub) -> None:
    stub.reply = lambda call: Reply(body=b" " * 500, drip=True)
    started, whole = _timed(make(stub, timeout=0.5))
    assert started < 1 and whole < 2
    # the threads left behind give up too, long before the answer would end
    for thread in threading.enumerate():
        if thread.name == "jay-sdk":
            thread.join(1)
            assert not thread.is_alive()


def test_a_body_without_end_is_not_read_out(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    stub.reply = lambda call: Reply(body=b"x" * 200_000, more=1)
    with make(stub).track(PROGRAM):
        pass
    assert "unreadable_answer" in warnings(caplog)[0]


def test_a_hung_jay_does_not_hold_the_process_open() -> None:
    # a name look-up that hangs: no socket timeout ever ends that thread
    code = (
        "import socket, time\n"
        "from jay_sdk import Jay\n"
        "socket.getaddrinfo = lambda *a, **k: time.sleep(60)\n"
        f"jay = Jay(report_key={KEY!r}, base_url='https://jay.invalid', timeout=0.2)\n"
        "with jay.track('a__b'):\n"
        "    pass\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=10)
    assert done.returncode == 0
    assert KEY.encode() not in done.stderr


def test_a_stop_is_raised_before_the_work(stub: Stub) -> None:
    stub.reply = stops
    done = []
    with pytest.raises(Stopped) as caught, make(stub).track(PROGRAM):
        done.append(1)
    assert done == [] and caught.value.code == "stopped"
    assert [c.kind for c in stub.calls] == ["start", "end"]
    assert stub.calls[1].body["outcome"] == "stopped"


@pytest.mark.parametrize("strict", [False, True])
def test_a_stop_is_a_200_that_names_the_run(stub: Stub, strict: bool) -> None:
    def reply(call: Call) -> Reply:
        if call.kind == "start":
            body = {"run_id": call.run_id, "stopped": True}
            return Reply(200, body, {"X-Request-Id": "r-9"})
        return refusal(401, "key_revoked")  # the end of a revoked key's stop

    stub.reply = reply
    with pytest.raises(Stopped) as caught, make(stub, strict=strict).track(PROGRAM):
        pytest.fail("the body ran")
    assert caught.value.request_id == "r-9"


@pytest.mark.parametrize(
    ("status", "named"),
    [(201, "its"), (401, "its"), (422, "its"), (503, "its"), (200, "another"), (200, "no")],
)
def test_what_is_not_jays_stop_is_no_stop(stub: Stub, status: int, named: str) -> None:
    def reply(call: Call) -> Reply:
        body: dict[str, Any] = {"service": "gateway", "stopped": True}
        if named != "no":
            body["run_id"] = call.run_id if named == "its" else "another-run"
        return Reply(status, body) if call.kind == "start" else good(call)

    stub.reply = reply
    done = []
    with make(stub).track(PROGRAM):
        done.append(1)
    # nothing is remembered: the next run works while Jay is away
    stub.reply = lambda call: Reply(silent=True)
    with make(stub, timeout=0.2).track(PROGRAM):
        done.append(2)
    assert done == [1, 2]


def test_strict_does_not_stop_the_work_when_jay_is_busy(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    stub.reply = lambda call: refusal(429, "too_many_requests")
    done = []
    with make(stub, strict=True).track(PROGRAM):
        done.append(1)
    assert done == [1]
    assert len(warnings(caplog)) == 1 and "too_many_requests" in warnings(caplog)[0]


REFUSALS = [
    (401, "key_revoked"),
    (403, "sdk_off"),
    (404, "program_unknown"),
    (409, "run_ended"),
    (413, "payload_too_large"),
    (422, "invalid_report"),
]
UNREADABLE: list[tuple[Reply, str]] = [
    (Reply(body=b"<html>Sign in to the network</html>"), "unreadable_answer"),
    (Reply(body=b""), "unreadable_answer"),
    (Reply(body={"run_id": "x"}), "unreadable_answer"),
    (Reply(body={"run_id": "x", "stopped": "true"}), "unreadable_answer"),
    (Reply(body=[True]), "unreadable_answer"),
    (Reply(body=b"[" * 60000), "unreadable_answer"),
    (Reply(body=b'{"stopped": false, "pad": "' + b"x" * 10_000_000 + b'"}'), "unreadable_answer"),
    (Reply(407, b"<html>proxy</html>"), "http_407"),
    (Reply(400, {"code": "Not A Code"}), "http_400"),
    (Reply(400, {"code": "jrp_leak"}), "http_400"),
]


@pytest.mark.parametrize(
    ("reply", "code"),
    [(refusal(status, code), code) for status, code in REFUSALS] + UNREADABLE,
    ids=[code for _, code in REFUSALS] + [str(i) for i in range(len(UNREADABLE))],
)
def test_a_refused_report_never_stops_the_work(
    stub: Stub, caplog: pytest.LogCaptureFixture, reply: Reply, code: str
) -> None:
    stub.reply = lambda call: reply
    done = []
    with make(stub).track(PROGRAM):
        done.append(1)
    assert done == [1]
    assert len(warnings(caplog)) == 1 and code in warnings(caplog)[0]
    # the end is still sent: after a fault or a full minute it can get through
    assert [c.kind for c in stub.calls] == ["start", "end"]

    with pytest.raises(JayError) as caught, make(stub, strict=True).track(PROGRAM):
        done.append(2)
    assert done == [1] and caught.value.code == code
    assert caught.value.request_id == reply.headers.get("X-Request-Id")


@pytest.mark.parametrize("status", [500, 502, 503, 504, 520, 530])
def test_strict_does_not_stop_the_work_while_jay_is_away(
    stub: Stub, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    stub.reply = lambda call: refusal(status, "unavailable")
    done = []
    with make(stub, strict=True).track(PROGRAM):
        done.append(1)
    assert done == [1]
    assert len(warnings(caplog)) == 1


def test_strict_does_not_stop_the_work_without_an_answer(stub: Stub) -> None:
    stub.reply = lambda call: Reply(silent=True)
    done = []
    with make(stub, strict=True, timeout=0.2).track(PROGRAM):
        done.append(1)
    assert done == [1]


def _end_refused(call: Call) -> Reply:
    return good(call) if call.kind == "start" else refusal(422, "too_old")


def test_a_refused_end(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    stub.reply = _end_refused
    with make(stub).track(PROGRAM):
        pass
    assert "too_old" in warnings(caplog)[0]
    with pytest.raises(JayError) as caught, make(stub, strict=True).track(PROGRAM):
        pass
    assert caught.value.code == "too_old"
    # never in the place of the work's own exception
    with pytest.raises(ZeroDivisionError), make(stub, strict=True).track(PROGRAM):
        raise ZeroDivisionError


def test_an_end_answered_by_something_else(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    stub.reply = lambda c: good(c) if c.kind == "start" else Reply(body=b"<html></html>")
    with make(stub).track(PROGRAM):
        pass
    assert "unreadable_answer" in warnings(caplog)[0]


def test_the_key_is_in_no_text(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    echo = {"code": KEY, "message": f"bad key {KEY}"}
    stub.reply = lambda call: Reply(401, echo, {"X-Request-Id": KEY})
    jay = make(stub, strict=True)
    with pytest.raises(JayError) as caught, jay.track(PROGRAM):
        pass
    for given in (KEY, f"x__{KEY}"):  # the key given where the program belongs
        with make(stub).track(given):
            pass
    texts = [repr(jay), str(jay), str(caught.value), repr(caught.value), caplog.text]
    texts += ["".join(traceback.format_exception(caught.value)), str(vars(caught.value))]
    texts += [call.path for call in stub.calls]
    assert "jrp_" not in "".join(texts)


@pytest.mark.parametrize("key", [KEY + "\nX-Other: 1", "jrp_ a", "jrp_é"])
def test_a_key_that_cannot_be_a_header(key: str) -> None:
    with pytest.raises(ValueError, match="JAY_REPORT_KEY") as caught:
        Jay(report_key=key, base_url="https://jay.invalid")
    assert "jrp_" not in "".join(traceback.format_exception(caught.value))


def test_settings_from_the_environment(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="JAY_REPORT_KEY"), Jay(base_url=stub.url).track(PROGRAM):
        pass
    monkeypatch.setenv("JAY_REPORT_KEY", KEY + "\n")  # as read from a file
    monkeypatch.setenv("JAY_BASE_URL", stub.url + "/")
    with Jay().track(PROGRAM):
        pass
    assert stub.calls[0].headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_a_timeout_that_is_no_wait(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        Jay(report_key=KEY, base_url="https://jay.invalid", timeout=timeout)


@pytest.mark.parametrize(
    "address",
    [
        "http://jay.example",
        "http://localhost.jay.example",
        "http://127.0.0.1.jay.example",
        "http://localhost@jay.example",
        "https://user:secret@jay.example",
        "http://localhost%2ejay.example",
        "http://jay.example\\@localhost",
        "ftp://localhost",
        "file:///etc/passwd",
        "jay.example",
        "https://",
        "https://jay.example?a=1",
        "https://jay.example#a",
        "https://jay.example:port",
        "https://jay .example",
        KEY,
    ],
)
def test_a_plain_http_address_is_refused(address: str) -> None:
    with pytest.raises(ValueError, match="JAY_BASE_URL") as caught:
        Jay(report_key=KEY, base_url=address)
    assert "jrp_" not in str(caught.value)


@pytest.mark.parametrize(
    "address",
    ["http://localhost:8", "http://127.0.0.1", "http://[::1]:8", "https://jay.example/in/front"],
)
def test_an_address_that_is_taken(address: str) -> None:
    Jay(report_key=KEY, base_url=address)


def test_a_redirect_is_not_followed(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    other = Stub()
    try:
        for status in (301, 302, 307, 308):
            stub.reply = lambda call, status=status: Reply(  # type: ignore[misc]
                status, b"", {"Location": other.url + call.path}
            )
            with make(stub).track(PROGRAM):
                pass
        assert other.calls == [] and other.violations == []
        assert "http_301" in warnings(caplog)[0]
    finally:
        other.close()


def test_a_proxy_never_sees_a_plain_call(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    proxy = Stub()
    try:
        for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
            monkeypatch.setenv(name, proxy.url)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        with make(stub).track(PROGRAM):
            pass
        assert proxy.calls == [] and len(stub.calls) == 2
    finally:
        proxy.close()


def test_the_client_names_itself(stub: Stub) -> None:
    with make(stub).track(PROGRAM):
        pass
    agent = f"jay-sdk-python/{jay_sdk.__version__}"
    assert [c.headers["user-agent"] for c in stub.calls] == [agent, agent]


def test_nested_and_parallel_runs_have_their_own_ids(stub: Stub) -> None:
    jay = make(stub)
    with jay.track(PROGRAM) as outer, jay.track(PROGRAM) as inner:
        assert outer.id != inner.id

    def work(n: int) -> None:
        with jay.track(PROGRAM) as run:
            run.note(run.id)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    ends = stub.of("end")
    assert len({c.run_id for c in ends}) == len(ends) == 10
    noted = [c for c in ends if "told" in c.body]
    assert len(noted) == 8
    assert all(c.body["told"]["note"] == c.run_id for c in noted)


def test_costs_from_many_threads_all_count(stub: Stub) -> None:
    with make(stub).track(PROGRAM) as run:

        def add() -> None:
            for _ in range(500):
                run.cost(usd="0.001")

        threads = [threading.Thread(target=add) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert stub.of("end")[0].body["told"]["cost_usd"] == "4.000"


def test_one_block_is_one_run(stub: Stub) -> None:
    block = make(stub).track(PROGRAM)
    with block:
        pass
    with pytest.raises(RuntimeError), block:
        pass
    assert len(stub.calls) == 2


def test_a_run_id_of_ones_own(stub: Stub) -> None:
    with make(stub).track(PROGRAM, run_id="invoices.2026-12-24:1") as run:
        pass
    assert run.id == "invoices.2026-12-24:1"
    assert {c.run_id for c in stub.calls} == {run.id}


@pytest.mark.parametrize("given", ["", "2026/12/24", "a b", "-a", "a" * 129, "a\n", "..", 7])
def test_a_run_id_jay_would_refuse(
    stub: Stub, caplog: pytest.LogCaptureFixture, given: Any
) -> None:
    done = []
    with make(stub).track(PROGRAM, run_id=given) as run:
        done.append(1)
    assert done == [1] and uuid.UUID(run.id)
    assert "invalid_report" in warnings(caplog)[0]
    with pytest.raises(JayError), make(stub, strict=True).track(PROGRAM, run_id=given):
        pytest.fail("the body ran")


@pytest.mark.parametrize(
    ("amounts", "sent"),
    [
        ([0.1, 0.2], "0.3"),
        ([1, 2], "3"),
        (["1e3"], "1000"),
        ([-0.0], "0.0"),
        (["0.00004", "0.00001"], "0.0001"),
        (["1e-999999"], "0.0000"),
        (["99999999.9999"], "99999999.9999"),
    ],
)
def test_cost_adds_up_as_text(stub: Stub, amounts: list[Any], sent: str) -> None:
    # the program's own decimal settings must not reach our sum
    with localcontext() as context, make(stub).track(PROGRAM) as run:
        context.prec = 2
        context.traps[Inexact] = True
        for amount in amounts:
            run.cost(usd=amount)
    assert stub.of("end")[0].body["told"]["cost_usd"] == sent


class Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("no words for it")


@pytest.mark.parametrize(
    "amount",
    [-1, "-0.01", 0.3 - (0.1 + 0.2), float("nan"), float("inf"), "sNaN", "ten", "0,42", None, True,
     "100000000", "1e999999999", 10**5000, Unprintable()],
    ids=[str(n) for n in range(14)],
)  # fmt: skip
def test_a_cost_that_is_none_is_left_out(
    stub: Stub, caplog: pytest.LogCaptureFixture, amount: Any
) -> None:
    done = []
    with make(stub, strict=True).track(PROGRAM) as run:
        run.cost(usd="0.40")
        run.cost(usd=amount)
        done.append(1)
    assert done == [1]
    end = stub.of("end")[0].body
    assert (end["outcome"], end["told"]) == ("succeeded", {"cost_usd": "0.40"})
    assert len(warnings(caplog)) == 1 and "cost" in warnings(caplog)[0]


def test_a_total_over_what_jay_takes_keeps_the_report(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    with make(stub).track(PROGRAM) as run:
        run.note("done")
        run.cost(usd="99999999")
        run.cost(usd="99999999")
    assert stub.of("end")[0].body["told"] == {"note": "done"}
    assert "cost" in warnings(caplog)[0]


@pytest.mark.parametrize(
    ("note", "sent"),
    [
        ("a\nb\tc", "a b c"),
        ("a\x00b\x1bc\u200bd\udcffe", "abcde"),
        ("é" * 300, "é" * 200),
        ("\x00" * 5 + "😀" * 250, "😀" * 200),
    ],
)
def test_a_note_is_cut_and_cleaned(stub: Stub, note: str, sent: str) -> None:
    with make(stub).track(PROGRAM) as run:
        run.note(note)
    assert stub.of("end")[0].body["told"] == {"note": sent}


def test_a_note_that_is_not_text(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    with make(stub).track(PROGRAM) as run:
        run.note(ValueError("row 7"))  # type: ignore[arg-type]
    assert "told" not in stub.of("end")[0].body
    assert "note" in warnings(caplog)[0]


def _clock(monkeypatch: pytest.MonkeyPatch, *moments: datetime) -> None:
    left = list(moments)
    monkeypatch.setattr(_track, "_now", lambda: left.pop(0))


def test_a_clock_that_jumps_back(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)
    _clock(monkeypatch, now, now - timedelta(hours=1))
    with make(stub).track(PROGRAM):
        pass
    body = stub.of("end")[0].body
    assert body["ended_at"] == body["started_at"] == now.isoformat()


def test_a_run_longer_than_jay_takes_back(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)
    _clock(monkeypatch, now - timedelta(days=8), now)
    with make(stub).track(PROGRAM):
        pass
    body = stub.of("end")[0].body
    assert "started_at" not in body and body["ended_at"] == now.isoformat()


def broken(*args: object, **kwargs: object) -> Any:
    raise TypeError("a bug of ours")


@pytest.mark.parametrize("part", ["quote", "_clean", "_now_at_the_end", "thread"])
def test_a_bug_of_ours_never_reaches_the_work(
    stub: Stub,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    part: str,
) -> None:
    jay = make(stub, strict=True)
    done = []
    if part == "thread":
        monkeypatch.setattr(threading.Thread, "start", broken)
    elif part != "_now_at_the_end":
        monkeypatch.setattr(_track, part, broken)
    with jay.track(PROGRAM) as run:
        done.append(1)
        run.note("x")
        if part == "_now_at_the_end":
            monkeypatch.setattr(_track, "_now", broken)
    assert done == [1]
    assert "internal_error" in warnings(caplog)[0]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork here")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_forked_child_does_not_end_the_run(stub: Stub) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    with make(stub).track(PROGRAM):
        child = os.fork()
        if child:
            os.waitpid(child, 0)
            assert [c.kind for c in stub.calls] == ["start"]
    if not child:
        os._exit(0)
    assert [c.kind for c in stub.calls] == ["start", "end"]


@pytest.mark.parametrize("error", [JayError, Stopped])
def test_an_error_crosses_processes(error: Callable[..., JayError]) -> None:
    again = pickle.loads(pickle.dumps(error("why", "sdk_off", "r-1")))
    assert type(again) is error and str(again) == "why"
    assert (again.code, again.request_id) == ("sdk_off", "r-1")


def test_the_key_travels_in_its_header_alone(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    jay = make(stub)
    with jay.track(PROGRAM, run_id=f"night-{KEY}") as run:
        run.note(f"key is {KEY}")
    assert uuid.UUID(run.id)
    for hidden in ("x" * 190 + KEY, KEY[:6] + "\u200b" + KEY[6:]):  # cut in two, or split
        with jay.track(PROGRAM) as run:
            run.note(hidden)
    with jay.track(KEY):
        pass
    assert len(stub.calls) == 6  # the key as a program is no call at all
    for call in stub.calls:
        assert call.headers.pop("authorization") == f"Bearer {KEY}"
        sent = call.path + str(call.headers) + call.raw.decode()
        assert KEY[:8] not in sent and "told" not in call.body
    assert "invalid_report" in warnings(caplog)[0]
    assert any("note" in line for line in warnings(caplog))
    assert "jrp_" not in caplog.text


@pytest.mark.parametrize("program", [None, b"finance__night", 7, "", KEY])
def test_a_program_that_is_no_name(
    stub: Stub, caplog: pytest.LogCaptureFixture, program: Any
) -> None:
    done = []
    with make(stub).track(program):
        done.append(1)
    assert done == [1] and stub.calls == []
    [warning] = warnings(caplog)
    assert "invalid_report" in warning and "program" in warning
    with pytest.raises(JayError) as caught, make(stub, strict=True).track(program):
        pytest.fail("the body ran")
    assert caught.value.code == "invalid_report"


def test_a_block_left_before_its_end_is_no_success(stub: Stub) -> None:
    def rows() -> Generator[int, None, None]:
        with make(stub).track(PROGRAM):
            yield from range(10)

    # a consumer that had enough, or one that died: nothing tells them apart
    source = rows()
    assert next(source) == 0
    source.close()

    async def night() -> None:
        with make(stub).track(PROGRAM):
            await asyncio.sleep(0)  # suspends once, with no loop

    unfinished = night()
    unfinished.send(None)
    unfinished.close()
    assert [c.body["outcome"] for c in stub.of("end")] == ["failed", "failed"]


@pytest.mark.parametrize(
    ("address", "why"),
    [
        ("https://jay.invalid", "gaierror"),
        ("http://127.0.0.1:1", "ConnectionRefusedError"),
        ("https://127.0.0.1:{stub}", "SSLError"),  # what answers there speaks no TLS
    ],
)
def test_why_there_was_no_answer(
    stub: Stub, caplog: pytest.LogCaptureFixture, address: str, why: str
) -> None:
    address = address.replace("{stub}", stub.url.rsplit(":", 1)[1])
    # Windows asks a closed port three times, for two seconds
    with Jay(report_key=KEY, base_url=address, timeout=10).track(PROGRAM):
        pass
    assert "no_answer" in warnings(caplog)[0] and why in warnings(caplog)[0]


# CPython 3.10 leaves a refused tunnel's socket to the garbage collector: collected here, quietly.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.filterwarnings("ignore::ResourceWarning")
def test_an_https_call_takes_the_environments_proxy(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[bytes] = []

    class Refusing(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            head = b""
            while (line := self.rfile.readline()) not in (b"\r\n", b""):
                head += line
            seen.append(head)
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Refusing) as proxy:
        threading.Thread(target=proxy.serve_forever, args=(0.05,), daemon=True).start()
        for name in ("https_proxy", "HTTPS_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_address[1]}")
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        with Jay(report_key=KEY, base_url="https://jay.invalid").track(PROGRAM):
            pass
        proxy.shutdown()
    gc.collect()
    assert seen[0].startswith(b"CONNECT jay.invalid:443 ")
    assert b"jrp_" not in b"".join(seen)
    assert "OSError" in warnings(caplog)[0]  # a refused tunnel


def test_a_log_handler_of_the_programs_that_fails(stub: Stub) -> None:
    class Failing(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            raise OSError("the log disk is full")

    stub.reply = lambda call: refusal(401, "key_revoked")
    done = []
    failing = Failing()
    logging.getLogger("jay_sdk").addFilter(failing)
    try:
        with pytest.raises(ZeroDivisionError), make(stub).track(PROGRAM) as run:
            done.append(1)
            run.note(5)  # type: ignore[arg-type]
            raise ZeroDivisionError
    finally:
        logging.getLogger("jay_sdk").removeFilter(failing)
    assert done == [1]


def test_a_very_long_note_does_not_hold_up_the_work(stub: Stub) -> None:
    long = "a" * 50_000_000
    with make(stub).track(PROGRAM) as run:
        run.note(long)
        began = time.monotonic()
    assert time.monotonic() - began < 0.5
    assert stub.of("end")[0].body["told"] == {"note": "a" * 200}


@pytest.mark.parametrize("before", ["\x00" * 210, "\x00" * 500, "x" * 100 + "\x00" * 115])
def test_no_piece_of_the_key_is_left_at_the_end_of_a_long_note(stub: Stub, before: str) -> None:
    with make(stub).track(PROGRAM) as run:
        run.note(before + KEY + "y" * 100)
    assert "jrp_" not in stub.of("end")[0].raw.decode()


def test_no_piece_of_the_secret_is_left_either(stub: Stub) -> None:
    secret = KEY.split("_", 2)[2]
    with make(stub).track(PROGRAM) as run:
        run.note("\x00" * 390 + secret + "y" * 100)
    assert secret[:4] not in stub.of("end")[0].raw.decode()


def test_a_program_that_is_no_text_runs_nothing_of_ones_own(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    ran = []

    class Loud:
        def __str__(self) -> str:
            ran.append("str")
            return "loud"

        __repr__ = __str__

    class Name(str):
        def __str__(self) -> str:
            ran.append("str")
            return "loud"

        __repr__ = __str__

    stub.reply = lambda call: refusal(401, "key_revoked")
    for program in (Loud(), Name(PROGRAM)):
        with make(stub).track(program):  # type: ignore[arg-type]
            pass
    assert ran == []
    assert "jay: '?'" in warnings(caplog)[0]


@pytest.mark.parametrize("copier", [pickle.dumps, copy.copy, copy.deepcopy])
def test_a_jay_is_not_pickled_or_copied(copier: Callable[[Jay], object]) -> None:
    for jay in (Jay(report_key=KEY, base_url="https://jay.invalid"), FakeJay()):
        with pytest.raises(TypeError, match="each process"):
            copier(jay)


def test_no_local_of_a_frame_prints_the_key(monkeypatch: pytest.MonkeyPatch, stub: Stub) -> None:
    """A time limit of the program's own lands while a report is waited for; a crash reporter
    then keeps the locals of every frame it went through.
    """

    class Late(BaseException):
        pass

    def late(*_: object) -> None:
        raise Late

    jay = make(stub)
    monkeypatch.setattr(_client, "wait_for", late)
    with pytest.raises(Late) as caught, jay.track(PROGRAM):
        pass
    shown = locals_of(caught.value)
    assert "bearer=" in shown and KEY.split("_")[-1] not in shown
