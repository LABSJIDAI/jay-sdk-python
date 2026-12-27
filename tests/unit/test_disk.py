"""What is remembered on disk: reports that wait, and a stop that holds."""

import json
import logging
import os
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from server import KEY, Call, Reply, Stub, good, refusal

from jay_sdk import Jay, JayError, Stopped, _disk, _track
from jay_sdk._disk import Disk

PROGRAM = "finance__night-invoices"
AWAY = Reply(503, {"code": "unavailable", "message": "no"})
posix = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="no owners or modes here")


@pytest.fixture(autouse=True)
def _the_warning_not_yet_said(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_disk, "_warned", False)


def make(stub: Stub, **options: Any) -> Jay:
    return Jay(report_key=KEY, base_url=stub.url, **options)


def away(call: Call) -> Reply:
    return AWAY


def stops(call: Call) -> Reply:
    if call.kind == "start":
        return Reply(body={"run_id": call.run_id, "stopped": True})
    return good(call)


def run(jay: Jay, fail: bool = False, program: str = PROGRAM) -> str:
    try:
        with jay.track(program) as current:
            if fail:
                raise ZeroDivisionError
    except ZeroDivisionError:
        pass
    return current.id


def folder(jay: Jay) -> Path:
    assert jay._disk is not None
    return jay._disk.folder


def files(jay: Jay, pattern: str = "*") -> list[Path]:
    return sorted(folder(jay).glob(pattern)) if folder(jay).exists() else []


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def sent(calls: list[Call]) -> list[tuple[str, str]]:
    return [(c.kind, c.run_id) for c in calls]


def report(at: datetime, run_id: str = "a") -> dict[str, Any]:
    return {
        "program": PROGRAM,
        "run_id": run_id,
        "body": {"outcome": "failed", "ended_at": at.isoformat()},
    }


def test_a_report_that_could_not_go_goes_next_time(stub: Stub) -> None:
    jay = make(stub)
    stub.reply = away
    first = run(jay)
    kept = [c.body for c in stub.calls]
    assert len(files(jay, "0*.json")) == 2
    stub.calls.clear()
    stub.reply = good
    second = run(make(stub))  # another process of the same program
    assert sent(stub.calls) == [
        ("start", second),
        ("end", second),
        ("start", first),
        ("end", first),
    ]
    assert [c.body for c in stub.calls[2:]] == kept  # with its own times
    assert files(jay, "0*.json") == []


def test_oldest_first_and_a_start_before_its_end(stub: Stub) -> None:
    jay = make(stub)
    stub.reply = away
    old = [run(jay, fail=True) for _ in range(3)]
    stub.calls.clear()
    stub.reply = good
    today = run(jay, fail=True)
    waiting = [(kind, run_id) for run_id in old for kind in ("start", "end")]
    assert sent(stub.calls) == [("start", today), ("end", today), *waiting]
    assert stub.of("end")[0].run_id == today


def test_an_end_that_got_through_takes_its_start_along(stub: Stub) -> None:
    jay = make(stub)
    stub.reply = lambda c: AWAY if c.kind == "start" else good(c)
    run(jay)
    assert files(jay, "0*.json") == []


@pytest.mark.parametrize(
    "answer",
    [
        AWAY,
        Reply(silent=True),
        Reply(body=b"<html>Sign in</html>"),
        Reply(302, b"", {"Location": "/elsewhere"}),
        refusal(429, "too_many_requests"),
        Reply(403, b"<html>proxy</html>"),
        Reply(407, b"<html>proxy</html>"),
        Reply(408, b""),
        Reply(400, {"code": "Not A Code"}),
    ],
)
def test_what_waits_after_an_answer_that_is_none(stub: Stub, answer: Reply) -> None:
    jay = make(stub, timeout=0.3)
    stub.reply = lambda c: answer
    run(jay)
    assert len(files(jay, "0*.json")) == 2


def test_a_report_refused_for_good_is_dropped(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    jay = make(stub)
    stub.reply = away
    old = run(jay)
    caplog.clear()
    stub.reply = lambda c: refusal(422, "too_old") if c.run_id == old else good(c)
    run(jay)
    assert files(jay, "0*.json") == []
    assert len(warnings(caplog)) == 1 and "too_old" in warnings(caplog)[0]


@pytest.mark.parametrize("answer", [Reply(silent=True), refusal(429, "too_many_requests")])
def test_no_answer_and_429_end_the_sending(stub: Stub, answer: Reply) -> None:
    jay = make(stub, timeout=0.3)
    stub.reply = away
    old = run(jay)
    stub.calls.clear()
    stub.reply = lambda c: answer if c.run_id == old else good(c)
    run(jay)
    assert len(stub.calls) == 3  # the first that could not go ends the sending
    assert len(files(jay, "0*.json")) == 2


@pytest.mark.parametrize(
    "answer",
    [
        refusal(500, "internal_error"),
        Reply(403, b"<html>proxy</html>"),
        Reply(408, b""),
        Reply(body=b"<html>Sign in</html>"),
    ],
)
def test_a_report_jay_keeps_failing_on_holds_up_nothing(stub: Stub, answer: Reply) -> None:
    # what waited goes only within the end's own time, which a busy machine can use up
    jay = make(stub, timeout=30)
    stub.reply = away
    first, second = run(jay), run(jay)
    stub.reply = lambda c: answer if c.run_id == first and c.kind == "start" else good(c)
    for _ in range(2):
        stub.calls.clear()
        run(jay)
        assert ("start", first) in sent(stub.calls)
        [left] = files(jay, "0*.json")
        assert json.loads(left.read_text())["body"]["run_id"] == first
    assert second != first


def test_a_run_sends_ten_of_what_waited_at_most(stub: Stub) -> None:
    jay = make(stub)
    assert jay._disk is not None
    now = datetime.now(timezone.utc)
    for n in range(100):
        jay._disk.keep(report(now - timedelta(minutes=200 - n), f"r{n}"))
    run(jay)
    assert len(stub.calls) == 12  # this run's own two, and ten
    assert [c.run_id for c in stub.calls[2:]] == [f"r{n}" for n in range(10)]
    stub.calls.clear()
    run(jay)
    assert [c.run_id for c in stub.calls[2:]] == [f"r{n}" for n in range(10, 20)]
    assert len(files(jay, "0*.json")) == 80


def test_nothing_waiting_is_sent_after_a_start_without_an_answer(stub: Stub) -> None:
    jay = make(stub)
    stub.reply = away
    old = run(jay)
    stub.calls.clear()
    stub.reply = lambda c: AWAY if c.kind == "start" else good(c)
    run(jay)
    assert old not in [c.run_id for c in stub.calls]


def test_sending_what_waits_is_within_the_bound_of_the_end(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    jay = make(stub, timeout=1)
    stub.reply = away
    old = run(jay)
    stub.reply = lambda c: Reply(silent=True) if c.run_id == old else good(c)
    for _ in range(3):
        with jay.track(PROGRAM):
            began = time.monotonic()
        assert time.monotonic() - began < 1.7
    assert len(files(jay, "0*.json")) == 2
    # a slow Jay is no broken folder
    assert not [w for w in warnings(caplog) if "state folder" in w]


@pytest.mark.parametrize(
    "other",
    [
        {"program": "finance__day"},
        {"report_key": "jrp_other_0123456789abcdefSECRET"},
        {"address": "/in/front"},
    ],
)
def test_nothing_is_sent_for_another_program_key_or_address(
    stub: Stub, other: dict[str, str]
) -> None:
    jay = make(stub)
    stub.reply = away
    old = run(jay)
    stub.calls.clear()
    stub.reply = good
    url = stub.url + other.get("address", "")
    later = Jay(report_key=other.get("report_key", KEY), base_url=url)
    run(later, program=other.get("program", PROGRAM))
    assert old not in [c.run_id for c in stub.calls]
    assert len(files(jay, "0*.json")) == 2
    if "address" in other:
        stub.violations.clear()  # the stub has no such path


def test_two_processes_send_the_same_waiting_report(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    stub.reply = away
    old = run(make(stub))
    caplog.clear()
    both = threading.Barrier(2, timeout=5)

    def reply(call: Call) -> Reply:
        if call.run_id == old and call.kind == "start":
            both.wait()  # neither has dropped the file yet
        return good(call)

    stub.reply = reply
    threads = [threading.Thread(target=run, args=(make(stub),)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [c.kind for c in stub.calls[2:] if c.run_id == old].count("start") == 2
    assert files(make(stub), "0*.json") == []
    assert warnings(caplog) == []


def test_a_file_that_another_program_reads_is_replaced_and_dropped(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    """Windows refuses both for as long as it is open."""
    disk = make(stub)._disk
    assert disk is not None
    disk.set_stopped(PROGRAM, on=True)
    [path] = disk.folder.glob("stop-*.json")
    for change in (lambda: disk.set_stopped(PROGRAM, on=True), lambda: disk.drop(path)):
        held = path.open("rb")
        threading.Timer(0.05, held.close).start()
        change()
        held.close()
    assert not path.exists() and warnings(caplog) == []


def test_a_waiting_start_is_never_later_than_its_end(
    stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    jay = make(stub)
    now = datetime.now(timezone.utc)
    moments = [now, now - timedelta(hours=1)]  # the clock is set back during the run
    with monkeypatch.context() as patch:
        patch.setattr(_track, "_now", lambda: moments.pop(0))
        stub.reply = away
        run(jay)
    stub.calls.clear()
    stub.reply = good
    run(jay)
    start, end = stub.calls[2:]
    assert (start.kind, end.kind) == ("start", "end")
    assert start.body["started_at"] == end.body["ended_at"] == now.isoformat()


def test_a_stop_is_remembered_while_jay_is_away(stub: Stub) -> None:
    jay = make(stub)
    stub.reply = stops
    with pytest.raises(Stopped):
        run(jay)
    [mark] = files(jay, "stop-*")
    at = json.loads(mark.read_text())["at"]
    stub.reply = away
    stub.calls.clear()
    with pytest.raises(Stopped) as caught, make(stub).track(PROGRAM):
        pytest.fail("the body ran")
    assert caught.value.code == "stopped" and at in str(caught.value)
    assert "last answer" in str(caught.value)
    # a run that never began is not reported, now or later
    assert [c.kind for c in stub.calls] == ["start"] and files(jay, "0*.json") == []
    stub.reply = good
    done = []
    with make(stub).track(PROGRAM):
        done.append(1)
    assert done == [1] and files(jay, "stop-*") == []


def test_a_stop_holds_without_an_answer(stub: Stub) -> None:
    jay = make(stub, timeout=0.3)
    stub.reply = stops
    with pytest.raises(Stopped):
        run(jay)
    stub.reply = lambda c: Reply(silent=True)
    with pytest.raises(Stopped), jay.track(PROGRAM):
        pytest.fail("the body ran")


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "key_revoked"),
        (401, "key_expired"),
        (403, "sdk_off"),
        (404, "program_unknown"),
        (409, "run_ended"),
        (422, "too_old"),
    ],
)
def test_a_refusal_that_means_no_stop_holds(stub: Stub, status: int, code: str) -> None:
    jay = make(stub)
    stub.reply = stops
    with pytest.raises(Stopped):
        run(jay)
    stub.reply = lambda c: refusal(status, code)
    done = []
    with jay.track(PROGRAM):
        done.append(1)
    assert done == [1] and files(jay, "stop-*") == []


@pytest.mark.parametrize(
    "answer",
    [
        refusal(401, "unauthenticated"),
        refusal(413, "payload_too_large"),
        refusal(422, "invalid_report"),
        refusal(429, "too_many_requests"),
        Reply(403, b"<html>proxy</html>"),
        Reply(404, b"<html>proxy</html>"),
        Reply(body=b"<html>Sign in</html>"),
        Reply(401, {"code": ["key_revoked"]}),
    ],
)
def test_an_answer_that_says_nothing_of_a_stop(stub: Stub, answer: Reply) -> None:
    stub.reply = stops
    with pytest.raises(Stopped):
        run(make(stub))
    stub.reply = lambda c: answer
    for strict in (False, True):
        with pytest.raises(Stopped), make(stub, strict=strict).track(PROGRAM):
            pytest.fail("the body ran")


def test_a_stop_heard_by_a_waiting_start_is_remembered(stub: Stub) -> None:
    jay = make(stub)
    stub.reply = away
    old = run(jay)
    stub.reply = lambda c: stops(c) if c.run_id == old else good(c)
    run(jay)
    assert len(files(jay, "stop-*")) == 1 and files(jay, "0*.json") == []


@pytest.mark.parametrize(
    ("status", "named"), [(503, "its"), (401, "its"), (200, "another"), (200, "no")]
)
def test_a_waiting_start_hears_only_jays_stop(stub: Stub, status: int, named: str) -> None:
    jay = make(stub)
    stub.reply = away
    old = run(jay)

    def reply(call: Call) -> Reply:
        if call.run_id != old or call.kind != "start":
            return good(call)
        body: dict[str, Any] = {"stopped": True}
        if named != "no":
            body["run_id"] = old if named == "its" else "another-run"
        return Reply(status, body)

    stub.reply = reply
    run(jay)
    assert files(jay, "stop-*") == []
    # and the start still waits for Jay's own answer
    [left] = files(jay, "0*.json")
    assert json.loads(left.read_text())["body"]["run_id"] == old


def test_a_strict_start_that_never_ran_does_not_wait(stub: Stub) -> None:
    jay = make(stub, strict=True)
    stub.reply = lambda c: refusal(401, "key_revoked")
    with pytest.raises(JayError):
        run(jay)
    assert files(jay) == []


def test_a_busy_jay_leaves_a_strict_start_waiting(stub: Stub) -> None:
    jay = make(stub, strict=True)
    stub.reply = lambda c: refusal(429, "too_many_requests")
    run(jay)
    assert len(files(jay, "0*.json")) == 2


@pytest.mark.parametrize("status", [201, 301, 302, 307, 308])
def test_strict_raises_for_a_wrong_address(stub: Stub, status: int) -> None:
    stub.reply = lambda c: Reply(status, {}, {"Location": "/elsewhere"})
    with pytest.raises(JayError) as caught, make(stub, strict=True).track(PROGRAM):
        pytest.fail("the body ran")
    assert caught.value.code == f"http_{status}"


def test_the_folder_cannot_be_made(
    stub: Stub, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    (tmp_path / "file").write_text("x")
    jay = make(stub, state_dir=tmp_path / "file")
    stub.reply = away
    done = []
    for _ in range(3):
        with jay.track(PROGRAM):
            done.append(1)
    assert done == [1, 1, 1]
    [warning] = [w for w in warnings(caplog) if "state folder" in w]
    assert "reports do not wait" in warning and "a stop is not remembered" in warning
    assert (tmp_path / "file").read_text() == "x"


@posix
def test_the_folder_cannot_be_written(stub: Stub, caplog: pytest.LogCaptureFixture) -> None:
    jay = make(stub)
    folder(jay).mkdir(parents=True)
    folder(jay).chmod(0o500)
    stub.reply = away
    done = []
    with jay.track(PROGRAM):
        done.append(1)
    folder(jay).chmod(0o700)
    assert done == [1] and files(jay) == []
    assert len([w for w in warnings(caplog) if "state folder" in w]) == 1


def test_a_full_disk_leaves_nothing_half_written(
    stub: Stub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def full(fd: int) -> None:
        raise OSError(28, "No space left on device")

    jay = make(stub)
    monkeypatch.setattr(os, "fsync", full)
    stub.reply = away
    run(jay)
    assert files(jay) == [] and list(folder(jay).glob(".*")) == []
    assert any("state folder" in w for w in warnings(caplog))


@pytest.mark.parametrize("which", ["folder", "base"])
@posix
def test_a_link_in_the_folders_place_is_not_followed(
    stub: Stub, tmp_path: Path, which: str
) -> None:
    jay = make(stub)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    place = folder(jay) if which == "folder" else folder(jay).parent
    place.parent.mkdir(parents=True, exist_ok=True)
    place.symlink_to(elsewhere)
    stub.reply = away
    run(jay)
    assert list(elsewhere.iterdir()) == []


@posix
def test_another_users_folder_is_not_used(stub: Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    jay = make(stub)
    stub.reply = stops
    with pytest.raises(Stopped):
        run(jay)
    monkeypatch.setattr(os, "geteuid", lambda: 12345)
    stub.reply = away
    done = []
    with jay.track(PROGRAM):
        done.append(1)
    assert done == [1] and files(jay, "0*.json") == []


@posix
def test_a_base_open_to_everyone_is_not_used(stub: Stub) -> None:
    jay = make(stub)
    folder(jay).parent.mkdir(parents=True)
    folder(jay).parent.chmod(0o777)
    stub.reply = away
    run(jay)
    assert not folder(jay).exists()


def test_a_disk_that_hangs(
    stub: Stub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    release = threading.Event()
    monkeypatch.setattr(Disk, "_there", lambda self, make: release.wait(30))
    jay = make(stub, timeout=0.3)
    stub.reply = away
    try:
        began = time.monotonic()
        run(jay)
        assert time.monotonic() - began < 2
        for _ in range(8):
            run(jay)
        hung = [t for t in threading.enumerate() if t.name == "jay-sdk-disk"]
        assert 0 < len(hung) <= 4  # no thread more for each run of a long program
        # the thread left behind may yet write: only what is known is said
        [line] = [w for w in warnings(caplog) if "state folder" in w]
        assert "may not wait" in line and "may not be remembered" in line
    finally:
        release.set()


def test_at_most_two_hundred_and_seven_days(tmp_path: Path) -> None:
    disk = Disk(tmp_path / "jay" / "a")
    now = datetime.now(timezone.utc)
    disk.keep(report(now - timedelta(days=8), "old"))
    assert disk.waiting() == []
    for n in range(205):
        disk.keep(report(now - timedelta(minutes=300 - n), f"r{n}"))
    assert [r["run_id"] for _, r in disk.waiting()] == [f"r{n}" for n in range(5, 205)]
    assert len(list(disk.folder.iterdir())) == 200


@pytest.mark.parametrize("reply", [away, good], ids=["away", "answering"])
def test_a_report_dropped_unsent_is_warned_of(
    stub: Stub, caplog: pytest.LogCaptureFixture, reply: Callable[[Call], Reply]
) -> None:
    jay = make(stub)
    assert jay._disk is not None
    now = datetime.now(timezone.utc)
    kept = [jay._disk.keep(report(now - timedelta(minutes=300 - n), f"r{n}")) for n in range(200)]
    for path in kept[-3:]:  # as if eight days old
        path.rename(path.with_name("0" * 6 + path.name[6:]))
    stub.reply = reply
    run(jay)
    [line] = [w for w in warnings(caplog) if "reports_dropped" in w]
    assert ": 3 waiting report" in line
    caplog.clear()
    run(jay)
    assert reply is away or not [w for w in warnings(caplog) if "reports_dropped" in w]


def test_how_many_were_dropped_is_counted_over_the_run(
    stub: Stub, caplog: pytest.LogCaptureFixture
) -> None:
    jay = make(stub)
    assert jay._disk is not None
    now = datetime.now(timezone.utc)
    for n in range(200):
        jay._disk.keep(report(now - timedelta(minutes=300 - n), f"r{n}"))
    stub.reply = away
    run(jay)  # one makes way for the start, one for the end
    [line] = [w for w in warnings(caplog) if "reports_dropped" in w]
    assert ": 2 waiting report" in line


def test_a_report_older_than_seven_days_is_not_sent(tmp_path: Path) -> None:
    disk = Disk(tmp_path / "jay" / "a")
    path = disk.keep(report(datetime.now(timezone.utc)))
    old = path.with_name("0" * 20 + path.name[20:])
    path.rename(old)
    assert disk.waiting() == [] and not old.exists()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b'{"program": "a", "run_',
        b"[1]",
        b"\xff\xfe",
        b"[" * 4000,
        b'{"program": "finance__night-invoices", "run_id": "../x", "body": {"outcome": "failed"}}',
        b'{"program": "finance__night-invoices", "run_id": "a", "body": {}}',
        b" " * 5000,
    ],
)
def test_a_broken_file_is_dropped(tmp_path: Path, content: bytes) -> None:
    disk = Disk(tmp_path / "jay" / "a")
    path = disk.keep(report(datetime.now(timezone.utc)))
    path.write_bytes(content)
    assert disk.waiting() == [] and not path.exists()


@posix
def test_a_link_or_a_pipe_in_a_files_place(tmp_path: Path) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    disk = Disk(tmp_path / "jay" / "a")
    now = datetime.now(timezone.utc)
    link, pipe = disk.keep(report(now, "a")), disk.keep(report(now, "b"))
    target = tmp_path / "target"
    target.write_bytes(link.read_bytes())
    link.unlink()
    link.symlink_to(target)
    pipe.unlink()
    os.mkfifo(pipe)
    assert disk.waiting() == []
    assert target.exists() and not link.is_symlink() and not pipe.exists()


def test_a_broken_mark_is_dropped(tmp_path: Path) -> None:
    disk = Disk(tmp_path / "jay" / "a")
    disk.set_stopped(PROGRAM, True)
    [mark] = disk.folder.iterdir()
    mark.write_bytes(b'{"program": "finance__night-invoices", "at": "\\u001b[2J"}')
    assert disk.stopped(PROGRAM) is None and not mark.exists()


def test_the_files_hold_no_key_and_are_the_users_alone(stub: Stub) -> None:
    jay = make(stub)
    secret = KEY.split("_", 2)[2]
    stub.reply = away
    for note in (KEY, f"the secret is {secret}"):
        with jay.track(PROGRAM) as current:
            current.note(note)
    with jay.track(PROGRAM, run_id=f"x-{secret}"), jay.track(f"x__{secret}"):
        pass
    _hold_no_key(folder(jay).parent, secret, reports=4)  # a start and an end of each run
    stub.reply = stops
    with pytest.raises(Stopped):
        run(make(stub, state_dir=folder(jay).parent))
    _hold_no_key(folder(jay).parent, secret, reports=0)  # and the mark of the stop


def _hold_no_key(base: Path, secret: str, reports: int) -> None:
    found = [base, *base.rglob("*")]
    assert len(list(base.rglob("0*.json"))) >= reports and len(found) > 2
    for path in found:
        assert "jrp_" not in path.name and secret not in path.name
        if path.is_file():
            content = path.read_bytes()
            assert b"jrp_" not in content and secret.encode() not in content
            assert set(json.loads(content)) <= {"program", "run_id", "body", "at"}
        if hasattr(os, "geteuid"):
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)


def test_two_programs_at_once_lose_nothing(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "from datetime import datetime, timezone\n"
        "from pathlib import Path\n"
        "from jay_sdk._disk import Disk\n"
        "now = datetime.now(timezone.utc).isoformat()\n"
        "sys.stdin.read()\n"
        "Disk(Path(sys.argv[1])).keep({'program': 'a__b', 'run_id': sys.argv[2],\n"
        "    'body': {'outcome': 'failed', 'ended_at': now}})\n"
    )
    place = tmp_path / "jay" / "a"
    command = [sys.executable, "-W", "error", "-c", code, str(place)]
    all_of_them = [subprocess.Popen([*command, f"r{n}"], stdin=subprocess.PIPE) for n in range(20)]
    for process in all_of_them:
        assert process.stdin is not None
        process.stdin.close()
    assert [process.wait(30) for process in all_of_them] == [0] * 20
    assert {r["run_id"] for _, r in Disk(place).waiting()} == {f"r{n}" for n in range(20)}


@pytest.mark.parametrize(
    ("given", "variable", "found"),
    [("given", "variable", "given"), (None, "variable", "variable"), (None, "", "home")],
)
def test_where_the_folder_is(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    given: str | None,
    variable: str,
    found: str,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "home"))
    monkeypatch.setenv("JAY_STATE_DIR", str(tmp_path / variable) if variable else "")
    state_dir = str(tmp_path / given) if given else None
    jay = Jay(report_key=KEY, base_url="https://jay.example", state_dir=state_dir)
    base = folder(jay).parent
    home = tmp_path / "home" / (Path("Jay") if os.name == "nt" else Path(".local/state/jay"))
    assert base == (home if found == "home" else tmp_path / found)
    assert not base.exists()  # making a Jay touches no disk
