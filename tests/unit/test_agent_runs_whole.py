"""A conversation, a line said to a task and its report as a file, over the wire and in
`FakeJay`.
"""

import asyncio
import errno
import os
import sys
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from agents import Small
from server import Reply, refusal
from tasks import Tasking, event, snapshot, waiting
from test_ask_waiting import locals_of

from jay_sdk import (
    Agent,
    AsyncJay,
    Busy,
    ClosedKinds,
    InvalidArguments,
    Jay,
    NotAllowed,
    NotReady,
    Refused,
    RunStopped,
    TryAgain,
    _agent_shown,
    _query,
)
from jay_sdk._conversation import _replace
from jay_sdk._reading import Cut
from jay_sdk.abilities import ask_person, reports
from jay_sdk.testing import FakeJay, anew, asks, gives, judges, makes_report, replies

START = "POST /sdk/v1/agent-runs"
SAID = "POST /sdk/v1/agent-runs/{id}/said"
STOP = "POST /sdk/v1/agent-runs/{id}/stop"
FILE = "GET /sdk/v1/agent-runs/{id}/files/{file}"
ERASE = "DELETE /sdk/v1/agent-conversations/{id}"


def _agent(**more: Any) -> Agent[Small]:
    said: dict[str, Any] = {"tools": [ask_person("role:lead"), reports], "conversations": True}
    said.update(more)
    return Agent("planner", description="P.", instructions="P.", output=Small, **said)


def _folder(tmp_path: Path) -> Path:
    """Apart: the pairing's own state is under `tmp_path`."""
    (tmp_path / "out").mkdir()
    return tmp_path / "out"


def _held(
    door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> tuple[threading.Event, threading.Event]:
    """A start that Jay holds until it is let go."""
    arrived, go_on = threading.Event(), threading.Event()
    own = door.agent_runs

    def held(call: Any) -> Reply:
        arrived.set()
        go_on.wait(5)
        return own(call)

    monkeypatch.setattr(door, "agent_runs", held)
    return arrived, go_on


def _filed(door: Tasking, name: str = "Week 1", **more: Any) -> Any:
    one = {"id": "0b9f1f4e-0000-4000-8000-000000000001", "name": name, "kind": "report"}
    door.snapshots = [snapshot(files=[one], **more)]
    return Jay().agents.run("planner", "Plan")


# Over the wire.


def test_a_task_alone_sends_no_conversation(door: Tasking) -> None:
    run = Jay().agents.run("planner", "Plan")
    assert "conversation" not in door.stub.of(START)[0].body  # an older Jay knows no such field
    assert run.conversation is None and run.anew is None
    assert run.files == () and run.said_unread == 0


def test_a_jay_without_the_four_fields_works_as_before(door: Tasking) -> None:
    older = snapshot()
    for name in ("conversation", "anew", "files", "said_unread"):
        del older[name]
    door.instead["agent-runs"] = [
        Reply(202, {"run": {**older, "id": "r1", "key": "k"}, "reused": False})
    ]
    run = Jay().agents.run("planner", "Plan")
    assert run.output == {"total": "31.5"}
    assert (run.conversation, run.anew, run.files, run.said_unread) == (None, None, (), 0)


def test_a_conversation_begins_with_new_and_goes_on_by_its_id(door: Tasking) -> None:
    talk = Jay().agents.conversation(_agent())
    assert talk.id is None
    first = talk.run("Plan")
    assert talk.id and first.conversation == talk.id
    assert talk.run("And Friday?").conversation == talk.id
    assert [one.body["conversation"] for one in door.stub.of(START)] == ["new", talk.id]
    again = Jay().agents.conversation("planner", talk.id)
    assert again.id == talk.id and again.run("More").conversation == talk.id


@pytest.mark.parametrize("given", [None, "0b9f1f4e-0000-4000-8000-00000000000a"])
def test_an_answer_that_does_not_echo_the_conversation_raises(
    door: Tasking, given: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jay_sdk._query.RETRY_FOR", 0.0)  # the stop of a task the stub has not
    run = snapshot(id="r1", key="k", conversation=None if given is None else "another")
    door.instead["agent-runs"] = [Reply(202, {"run": run, "reused": False})]
    talk = Jay().agents.conversation("planner", given)
    with pytest.raises(Refused, match="older than this jay-sdk") as caught:
        talk.run("SECRET-TASK")
    assert talk.id == given and "SECRET-TASK" not in locals_of(caught.value)


def test_an_agent_without_conversations_is_refused_before_anything_is_sent(door: Tasking) -> None:
    with pytest.raises(Refused, match=r"planner.*conversations=True") as caught:
        Jay().agents.conversation(_agent(conversations=False))
    assert caught.value.code == "conversations_not_held" and door.stub.calls == []
    with pytest.raises(InvalidArguments, match="id"):
        Jay().agents.conversation("planner", "a/b")


@pytest.mark.parametrize(
    ("status", "code", "kind", "words"),
    [
        (409, "conversations_not_held", Refused, "conversations=True"),
        (404, "conversation_unknown", Refused, "begin one"),
        (409, "conversation_busy", Busy, "has not ended"),
        (409, "ability_off", NotAllowed, "owner"),
    ],
)
def test_a_start_refused_says_what_to_do(
    door: Tasking, status: int, code: str, kind: type[Refused], words: str
) -> None:
    body = {"code": code, "message": "no", "ability": "reports"}
    door.instead["agent-runs"] = [Reply(status, body)]
    with pytest.raises(kind, match=words) as caught:
        Jay().agents.conversation("planner").run("Plan")
    assert caught.value.code == code
    if code == "ability_off":
        assert "reports" in str(caught.value)


def test_erase_goes_to_jay_and_the_second_time_it_is_unknown(door: Tasking) -> None:
    talk = Jay().agents.conversation("planner")
    talk.erase()  # nothing has begun
    assert door.stub.of(ERASE) == []
    talk.run("Plan")
    talk.erase()
    assert door.erased == [talk.id]
    with pytest.raises(Refused) as caught:
        talk.erase()
    assert caught.value.code == "conversation_unknown"


def test_a_line_is_said_again_under_its_id_after_a_lost_answer(door: Tasking) -> None:
    run = Jay().agents.run("planner", "Plan")
    door.lose.add("said")
    run.say("Bring Zürich's orders too \U0001f600")
    first, second = [one.body for one in door.stub.of(SAID)]
    assert first == second and len(door.lines) == 1
    run.say("Bring Zürich's orders too \U0001f600")
    assert len(door.lines) == 2  # the same words again are another line


def test_a_line_whose_body_came_too_late_is_sent_again_as_one_line(door: Tasking) -> None:
    run = Jay().agents.run("planner", "Plan")
    door.instead["said"] = [refusal(408, "body_too_slow")]
    run.say("Bring it")
    first, second = [one.body for one in door.stub.of(SAID)]
    assert first == second and len(door.lines) == 1


def test_the_longest_line_fits_the_body_jay_takes(door: Tasking) -> None:
    Jay().agents.run("planner", "Plan").say("\U0001f600" * 2000)  # the stub measures it


@pytest.mark.parametrize(
    ("status", "body", "words"),
    [
        (409, {"code": "task_ended"}, "give a new task"),
        (409, {"code": "too_many_said"}, "20 lines"),
        (422, {"code": "invalid_request", "field": "words"}, "1 to 2,000 characters"),
        (404, {"code": "not_found"}, "older than this jay-sdk"),
        (404, {"code": "agent_run_unknown"}, "no such task"),
    ],
)
def test_a_line_refused_says_why(
    door: Tasking, status: int, body: dict[str, str], words: str
) -> None:
    run = Jay().agents.run("planner", "Plan")
    door.instead["said"] = [Reply(status, {**body, "message": "no"})]
    with pytest.raises(Refused, match=words) as caught:
        run.say("SECRET-LINE")
    assert "SECRET-LINE" not in locals_of(caught.value)


def test_said_is_an_event_and_unread_lines_are_counted(door: Tasking) -> None:
    door.log = [event(1, "said"), event(2, "ended")]
    door.snapshots = [snapshot(said_unread=1, last_event=2)]
    run = Jay().agents.run("planner", "Plan")
    assert [one.kind for one in run.events()] == ["said", "ended"]
    assert run.said_unread == 1


def test_a_report_is_saved_whole_and_replaces_what_was_there(door: Tasking, tmp_path: Path) -> None:
    tmp_path = _folder(tmp_path)
    run = _filed(door)
    [report] = run.files
    assert report.name == "Week 1" and "Week" not in repr(report)
    target = tmp_path / "out.pdf"
    target.write_bytes(b"old")
    assert report.save(target) == target and target.read_bytes() == door.pdf
    report.save(str(target), format="docx", lang="en")
    first, second = [one.query for one in door.stub.of(FILE)]
    assert first == {"format": "pdf"} and second == {"format": "docx", "lang": "en"}
    assert os.listdir(tmp_path) == ["out.pdf"]


@pytest.mark.parametrize(
    ("name", "saved"),
    [
        ("Week 1", "Week 1.pdf"),
        ("Café stock.pdf", "Café stock.pdf"),
        ("../../etc/passwd", "etcpasswd.pdf"),
        ("..\\..\\x", "x.pdf"),
        (".hidden", "hidden.pdf"),
        ("CON", "_CON.pdf"),
        ("lpt1.old", "_lpt1.old.pdf"),
        ('a<b>:"c|?*\n', "abc.pdf"),
        ("...", "report.pdf"),
        ("é" * 300, "é" * 100 + ".pdf"),
    ],
)
def test_a_folder_takes_the_file_under_a_safe_name(
    door: Tasking, tmp_path: Path, name: str, saved: str
) -> None:
    tmp_path = _folder(tmp_path)
    [report] = _filed(door, name).files
    assert report.save(tmp_path) == tmp_path / saved
    assert os.listdir(tmp_path) == [saved]


@pytest.mark.parametrize(
    "broken",
    [
        Reply(200, b"%PDF half", more=100, short=True),
        Reply(502, {"code": "file_not_made", "message": "no"}),
    ],
)
def test_a_download_that_breaks_leaves_the_old_file_and_no_half(
    door: Tasking, tmp_path: Path, broken: Reply, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path = _folder(tmp_path)
    monkeypatch.setattr("jay_sdk._query.RETRY_FOR", 0.0)
    [report] = _filed(door).files
    target = tmp_path / "out.pdf"
    target.write_bytes(b"old")
    door.instead["{file}"] = [broken]
    with pytest.raises(Refused):
        report.save(target)
    assert target.read_bytes() == b"old" and os.listdir(tmp_path) == ["out.pdf"]


def test_busy_is_waited_out_for_a_file(door: Tasking, tmp_path: Path) -> None:
    tmp_path = _folder(tmp_path)
    [report] = _filed(door).files
    door.instead["{file}"] = [refusal(503, "busy")]
    assert report.save(tmp_path).read_bytes() == door.pdf
    assert len(door.stub.of(FILE)) == 2


@pytest.mark.parametrize(
    ("status", "code", "kind", "words"),
    [
        (503, "unavailable", Refused, "try again later"),
        (502, "file_not_made", Refused, "could not make the file"),
        (404, "file_unknown", Refused, "run.files"),
        (403, "needs_real_data", NotAllowed, "made-up"),
        (403, "closed_kinds", ClosedKinds, "salary"),
    ],
)
def test_a_file_that_is_refused_says_why_and_is_asked_once(
    door: Tasking, tmp_path: Path, status: int, code: str, kind: type[Refused], words: str
) -> None:
    tmp_path = _folder(tmp_path)
    [report] = _filed(door).files
    body = {"code": code, "message": "no", "kinds": ["salary"]}
    headers = {"Retry-After": "300"} if code == "unavailable" else {}
    door.instead["{file}"] = [Reply(status, body, headers)] * 3
    with pytest.raises(kind, match=words) as caught:
        report.save(tmp_path)
    assert caught.value.code == code and len(door.stub.of(FILE)) == 1
    assert os.listdir(tmp_path) == []


def test_only_the_formats_and_languages_of_jay(door: Tasking, tmp_path: Path) -> None:
    [report] = _filed(door).files
    for wrong in ({"format": "xlsx"}, {"lang": "de"}):
        with pytest.raises(InvalidArguments):
            report.save(tmp_path, **wrong)
    assert door.stub.of(FILE) == []


def test_the_async_twins(door: Tasking, tmp_path: Path) -> None:
    tmp_path = _folder(tmp_path)

    async def go() -> None:
        jay = AsyncJay()
        talk = jay.agents.conversation("planner")
        door.snapshots = [
            snapshot(files=[{"id": "f1", "name": "Week", "kind": "report"}], said_unread=2)
        ]
        run = await talk.run("Plan")
        assert talk.id and run.conversation == talk.id and run.anew is None
        assert run.said_unread == 2
        await run.say("more")
        [report] = run.files
        assert report.name == "Week"
        assert (await report.save(tmp_path)).read_bytes() == door.pdf
        await talk.erase()
        assert door.erased == [talk.id]

    asyncio.run(go())


def test_jay_dev_shows_a_line_said_and_a_task_that_began_anew(
    door: Tasking, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    door.log = [event(1, "step_begun"), event(2, "said"), event(3, "ended")]
    door.snapshots = [snapshot(anew="reads_gone", last_event=3)]
    monkeypatch.setenv("JAY_DEV_PID", "1")
    Jay().agents.run("planner", "Plan", key="k")
    shown = capsys.readouterr().err
    assert "jay dev: said\n" in shown
    assert shown.count("began anew: reads_gone") == 1


def test_while_the_first_run_is_on_its_way_a_second_is_busy(
    door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrived, go_on = _held(door, monkeypatch)
    talk = Jay().agents.conversation("planner")
    first = threading.Thread(target=lambda: talk.run("Plan"))
    first.start()
    assert arrived.wait(5)
    with pytest.raises(Busy) as caught:
        talk.run("And Friday?")
    assert caught.value.code == "conversation_busy"
    go_on.set()
    first.join(5)
    assert talk.id and len(door.stub.of(START)) == 1


def test_the_first_run_that_failed_lets_the_next_one_in(door: Tasking) -> None:
    talk = Jay().agents.conversation("planner")
    door.instead["agent-runs"] = [refusal(409, "not_approved")]
    with pytest.raises(Refused):
        talk.run("Plan")
    talk.run("Plan")
    assert talk.id


def test_the_async_first_run_alone_is_sent(door: Tasking, monkeypatch: pytest.MonkeyPatch) -> None:
    arrived, go_on = _held(door, monkeypatch)

    async def go() -> None:
        talk = AsyncJay().agents.conversation("planner")
        first = asyncio.create_task(talk.run("Plan"))
        assert await asyncio.to_thread(arrived.wait, 5)
        with pytest.raises(Busy):
            await talk.run("And Friday?")
        go_on.set()
        await first
        assert talk.id and len(door.stub.of(START)) == 1

    asyncio.run(go())


def test_the_bytes_and_jays_name_stay_out_of_a_failed_save(
    door: Tasking, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path = _folder(tmp_path)
    [report] = _filed(door, "SECRET-NAME").files

    def full(source: Any, target: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", str(target))

    monkeypatch.setattr("jay_sdk._conversation.os.replace", full)
    with pytest.raises(OSError, match="No space") as caught:
        report.save(tmp_path)
    assert caught.value.errno == errno.ENOSPC and caught.value.filename == str(tmp_path)
    assert caught.value.__context__ is None and os.listdir(tmp_path) == []
    kept = locals_of(caught.value)
    assert "SECRET-NAME" not in kept and "SECRET-REPORT" not in kept


def test_the_fakes_bytes_are_not_shown(tmp_path: Path) -> None:
    run = _fake(makes_report("Week", b"SECRET-BYTES"), GIVES).agents.run(_agent(), "Plan")
    with pytest.raises(OSError) as caught:
        run.files[0].save(tmp_path / "gone" / "out.pdf")
    assert "SECRET-BYTES" not in locals_of(caught.value)


@pytest.mark.skipif(sys.platform == "win32", reason="no modes there")
def test_a_file_that_is_there_keeps_its_mode_and_a_new_one_is_the_users(
    door: Tasking, tmp_path: Path
) -> None:
    tmp_path = _folder(tmp_path)
    [report] = _filed(door).files
    target = tmp_path / "old.pdf"
    target.write_bytes(b"old")
    target.chmod(0o640)
    report.save(target)
    assert target.stat().st_mode & 0o777 == 0o640
    assert report.save(tmp_path / "new.pdf").stat().st_mode & 0o777 == 0o600


def test_a_folder_that_is_not_there_is_no_file_name(door: Tasking, tmp_path: Path) -> None:
    tmp_path = _folder(tmp_path)
    [report] = _filed(door).files
    with pytest.raises(InvalidArguments, match="folder that is not there"):
        report.save(f"{tmp_path}/reports/")
    assert os.listdir(tmp_path) == [] and door.stub.of(FILE) == []


def test_an_empty_204_answers_a_delete_alone(door: Tasking) -> None:
    door.instead["{id}"] = [Reply(204)]
    with pytest.raises(Refused) as caught:
        _query._send(Jay(), "GET", "/sdk/v1/agent-runs/r1", None, Cut())
    assert caught.value.code == "bad_answer"


@pytest.mark.parametrize("lost", ["{id}", None])
def test_erase_sent_again_after_a_lost_answer_is_done(door: Tasking, lost: str | None) -> None:
    talk = Jay().agents.conversation("planner")
    talk.run("Plan")
    if lost:
        door.lose.add(lost)
        talk.erase()
        assert door.erased == [talk.id] and len(door.stub.of(ERASE)) == 2
    else:
        door.instead["{id}"] = [refusal(404, "conversation_unknown")]
        with pytest.raises(Refused):
            talk.erase()


@pytest.mark.parametrize(
    ("stop", "said"), [([], "was stopped"), ([refusal(403, "stopped")], "may still run")]
)
def test_a_task_that_was_begun_without_the_echo_is_stopped(
    door: Tasking, stop: list[Reply], said: str
) -> None:
    ident = "0b9f1f4e-0000-4000-8000-000000000009"
    run = snapshot("working", id=ident, key="k")
    door.instead["agent-runs"] = [Reply(202, {"run": run, "reused": False})]
    door.instead["stop"] = list(stop)
    with pytest.raises(Refused, match=said) as caught:
        Jay().agents.conversation("planner").run("Plan")
    assert ident in str(caught.value) and len(door.stub.of(STOP)) == 1


def test_jay_dev_takes_the_next_key_for_another_conversation(
    door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JAY_DEV_PID", "1")
    jay = Jay()
    one = jay.agents.conversation("planner", "0b9f1f4e-0000-4000-8000-00000000000a")
    two = jay.agents.conversation("planner", "0b9f1f4e-0000-4000-8000-00000000000b")
    first = one.run("Plan")
    _agent_shown._handed.clear()  # as `jay dev` starts the program again
    second = two.run("Plan")
    keys = [call.body["key"] for call in door.stub.of(START)]
    assert first.id != second.id and second.conversation == two.id
    assert len(keys) == 3 and keys[0] == keys[1] != keys[2]


def test_say_looks_again(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay().agents.run("planner", "Plan")
    assert run.said_unread == 0
    door.snapshots = [waiting(said_unread=1)]
    run.say("more")
    assert run.said_unread == 1


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_a_disk_that_takes_no_mode_still_takes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    asked: list[int] = []

    def refused(handle: int, mode: int) -> None:
        asked.append(mode)
        raise PermissionError(errno.EPERM, "Operation not permitted")  # vfat says so

    monkeypatch.setattr(os, "fchmod", refused, raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    _replace(tmp_path / "out.pdf", b"whole")
    assert (tmp_path / "out.pdf").read_bytes() == b"whole"
    assert os.listdir(tmp_path) == ["out.pdf"]
    assert bool(asked) == (platform != "win32")  # there a read-only copy could not be moved


def test_an_id_kept_in_capitals_is_the_same_conversation(door: Tasking) -> None:
    ident = "0b9f1f4e-0000-4000-8000-00000000000a"
    run = snapshot(id="0b9f1f4e-0000-4000-8000-000000000009", key="k", conversation=ident)
    door.instead["agent-runs"] = [Reply(202, {"run": run, "reused": False})]
    talk = Jay().agents.conversation("planner", ident.upper())
    assert talk.run("Plan").conversation == ident
    assert door.stub.of(STOP) == []


def test_erase_while_the_first_run_is_on_its_way_is_busy(
    door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrived, go_on = _held(door, monkeypatch)
    talk = Jay().agents.conversation("planner")
    first = threading.Thread(target=lambda: talk.run("Plan"))
    first.start()
    assert arrived.wait(5)
    with pytest.raises(Busy) as caught:
        talk.erase()
    assert caught.value.code == "conversation_busy" and door.stub.of(ERASE) == []
    go_on.set()
    first.join(5)
    talk.erase()
    assert door.erased == [talk.id]


def test_say_does_not_wait_long_for_its_second_look(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay(timeout=1).agents.run("planner", "Plan")
    door.silent.add("{id}")
    began = time.monotonic()
    run.say("more")  # the line is taken: a silent Jay holds it no longer than the call may
    assert time.monotonic() - began < 10


@dataclass
class _Ok:
    ok: bool


def test_a_stray_judges_says_which_check_sent_the_result_back() -> None:
    picky = Agent(
        "picky",
        description="d",
        instructions="i",
        output=_Ok,
        done_when=["It is so"],
    )

    @picky.check
    def never(result: _Ok) -> None:
        """Never."""
        raise TryAgain("Count again")

    jay = FakeJay().script([gives(_Ok(True)), judges("holds")])
    with pytest.raises(AssertionError, match="never: Count again"):
        jay.agents.run(picky, "Look")


def test_the_fake_refuses_an_old_key_on_an_erased_conversation() -> None:
    jay = _fake(GIVES)
    talk = jay.agents.conversation(_agent())
    run = talk.run("Plan", key="monday")
    talk.erase()
    with pytest.raises(Refused) as caught:
        talk.run("Plan", key="monday")
    assert caught.value.code == "conversation_unknown"
    assert jay.agents.get(run.id).state == "done"


def test_a_result_not_taken_is_the_last_thing_a_stray_judges_says() -> None:
    picky = Agent("picky", description="d", instructions="i", output=_Ok, done_when=["So"])

    @picky.check
    def never(result: _Ok) -> None:
        """Never."""
        raise TryAgain("Count again")

    big = {"ok": True, "k" * 201: 1}  # a key too long: not taken, and no round
    jay = FakeJay().script([gives(_Ok(True)), gives(big), judges("holds")])
    with pytest.raises(AssertionError, match="not taken:") as caught:
        jay.agents.run(picky, "Look")
    assert "Count again" not in str(caught.value)


def test_the_fake_takes_a_conversations_id_in_capitals() -> None:
    jay = _fake(GIVES)
    agent = _agent()
    first = jay.agents.conversation(agent)
    first.run("Plan", key="monday")
    assert first.id
    again = jay.agents.conversation(agent, first.id.upper())
    assert again.run("Plan", key="friday").conversation == first.id
    again.erase()


def test_an_old_key_after_erase_with_no_conversation_named_gives_the_task() -> None:
    jay = _fake(GIVES)
    talk = jay.agents.conversation(_agent())
    run = talk.run("Plan", key="monday")
    talk.erase()
    old = jay.agents.run(_agent(), "Plan", key="monday")
    assert old.id == run.id and old.conversation is None
    assert jay.agents.get(run.id).conversation is None
    with pytest.raises(Refused) as caught:  # its words first, as Jay
        talk.run("Other", key="monday")
    assert caught.value.code == "key_used"


def test_events_end_at_their_time(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay(timeout=1).agents.run("planner", "Plan")
    with pytest.raises(NotReady):
        list(run.events(timeout=0.5))

    async def read() -> None:
        found = await AsyncJay(timeout=1).agents.get(run.id)
        async for _ in found.events(timeout=0.5):
            pass

    with pytest.raises(NotReady):
        asyncio.run(read())
    with pytest.raises(InvalidArguments, match="timeout"):
        next(run.events(timeout=-1))


def _read(run: Any, seen: list[int], *, timeout: float = 0, wire: bool = True) -> None:
    """The events of `run` into `seen`, by the sync client and then by the async one."""
    for one in run.events(after=0, timeout=timeout):
        seen.append(one.n)
    if not wire:
        return

    async def read() -> None:
        found = await AsyncJay(timeout=1).agents.get(run.id)
        async for one in found.events(after=0, timeout=timeout):
            seen.append(one.n)

    asyncio.run(read())


def test_a_finished_task_gives_every_event_with_no_time_to_wait(door: Tasking) -> None:
    door.snapshots, door.log = [snapshot("done")], [event(1), event(2), event(3)]
    real = Jay(timeout=1).agents.run("planner", "Plan")
    fake = _fake(GIVES).agents.run(_agent(), "P")
    seen: list[int] = []
    _read(real, seen)
    assert seen == [1, 2, 3, 1, 2, 3]
    seen.clear()
    _read(fake, seen, wire=False)
    assert seen and seen == [one.n for one in fake.events(after=0)]


def test_a_task_that_ends_while_an_event_is_handled_ends_the_loop(door: Tasking) -> None:
    door.snapshots, door.log = [snapshot("working")], [event(1)]
    run = Jay(timeout=1).agents.run("planner", "Plan")

    def end() -> None:
        door.log.append(event(2))
        door.snapshots = [snapshot("done")]

    seen: list[int] = []
    for one in run.events(timeout=0.3):
        seen.append(one.n)
        if one.n == 1:
            time.sleep(0.4)
            end()
    assert seen == [1, 2] and run.state == "done"
    door.snapshots, door.log = [snapshot("working")], [event(1)]

    async def read() -> None:
        found = await AsyncJay(timeout=1).agents.get(run.id)
        async for one in found.events(timeout=0.3):
            seen.append(one.n)
            if one.n == 1:
                await asyncio.sleep(0.4)
                end()

    seen.clear()
    asyncio.run(read())
    assert seen == [1, 2]


def test_a_waiting_tasks_unread_events_come_before_not_ready(door: Tasking) -> None:
    door.snapshots, door.log = [waiting()], [event(1), event(2), event(3, "waits")]
    run = Jay(timeout=1).agents.run("planner", "Plan")
    seen: list[int] = []
    with pytest.raises(NotReady, match="waits for person"):
        _read(run, seen, wire=False)
    assert seen == [1, 2, 3]

    async def read() -> None:
        found = await AsyncJay(timeout=1).agents.get(run.id)
        async for one in found.events(after=0, timeout=0):
            seen.append(one.n)

    seen.clear()
    with pytest.raises(NotReady, match="waits for person"):
        asyncio.run(read())
    assert seen == [1, 2, 3]


@pytest.mark.parametrize("read", ["events", "wait"])
def test_not_ready_says_nothing_old_of_waiting(door: Tasking, read: str) -> None:
    door.snapshots = [waiting()]
    run = Jay(timeout=1).agents.run("planner", "Plan")

    def late() -> str:
        with pytest.raises(NotReady) as caught:
            list(run.events(timeout=0)) if read == "events" else run.wait(timeout=0)
        return str(caught.value)

    door.snapshots = [snapshot("working")]  # it went on, and no new event says so
    assert "waits for" not in late()
    door.snapshots = [waiting()]
    assert "waits for person" in late()
    door.instead["{id}"] = [refusal(503, "unavailable")] * 20  # the task cannot be looked at
    assert "waits for" not in late()


# In `FakeJay`.


def _fake(*steps: Any) -> FakeJay:
    return FakeJay().script(list(steps))


GIVES = gives(Small(Decimal("1")))


def test_the_fake_keeps_a_conversation() -> None:
    jay, agent = _fake(GIVES), _agent()
    talk = jay.agents.conversation(agent)
    first = talk.run("Plan", key="a")
    assert talk.id and first.conversation == talk.id and first.anew is None
    assert jay.agents.conversation(agent, talk.id).run("Plan", key="a").id == first.id
    # "new" again under its key is the same task, and its conversation comes back
    assert jay.agents.conversation(agent).run("Plan", key="a").conversation == talk.id
    jay.script([anew("reads_gone"), GIVES])
    second = talk.run("And Friday?")
    assert second.conversation == talk.id and second.anew == "reads_gone"
    with pytest.raises(Refused) as caught:
        jay.agents.run(agent, "Plan", key="a")  # it is the conversation's
    assert caught.value.code == "key_used"


def test_the_fake_refuses_what_jay_would() -> None:
    jay, agent = _fake(asks("Sure?", why="x")), _agent()
    talk = jay.agents.conversation(agent)
    talk.run("Plan")
    with pytest.raises(Busy) as busy:
        talk.run("And?")
    assert busy.value.code == "conversation_busy"
    for unknown in (
        jay.agents.conversation(agent, "nobody").run,
        jay.agents.conversation(agent, "nobody").erase,
    ):
        with pytest.raises(Refused) as caught:
            unknown(*(["Plan"] if unknown.__name__ == "run" else []))
        assert caught.value.code == "conversation_unknown"
    with pytest.raises(Refused, match="conversations=True"):
        jay.agents.conversation(_agent(conversations=False))
    with pytest.raises(AssertionError, match="anew"):
        _fake(anew("version"), GIVES).agents.run(agent, "Plan")
    with pytest.raises(ValueError):
        anew("because")


def test_the_fake_erases_a_conversation_and_stops_its_task() -> None:
    jay, agent = _fake(asks("Sure?", why="x")), _agent()
    talk = jay.agents.conversation(agent)
    run = talk.run("Plan")
    talk.erase()
    assert (run.state, run.reason, run.question) == ("stopped", "erased", None)
    assert run.transcript() == []
    with pytest.raises(RunStopped):
        _ = run.output
    for again in (talk.erase, lambda: talk.run("Plan")):
        with pytest.raises(Refused) as caught:
            again()
        assert caught.value.code == "conversation_unknown"


def test_the_fake_reads_a_line_at_the_next_step() -> None:
    run = _fake(asks("Sure?", why="x"), replies("yes"), GIVES).agents.run(_agent(), "Plan")
    assert run.state == "done"
    with pytest.raises(Refused) as ended:
        run.say("late")
    assert ended.value.code == "task_ended"

    run = _fake(asks("Sure?", why="x")).agents.run(_agent(), "Plan")
    run.say("Friday too")
    assert run.said_unread == 1 and run.state == "waiting"
    assert run.question
    with pytest.raises(AssertionError, match="ends without gives"):
        run.answer(run.question, "yes")
    assert run.said_unread == 1  # no step came to read it


def test_the_fake_counts_a_line_that_no_step_read() -> None:
    jay = _fake(asks("Sure?", why="x"))
    run = jay.agents.run(_agent(), "Plan")
    run.say("Friday too")
    run.stop()
    assert run.said_unread == 1
    for wrong in ("", "x" * 2001):
        with pytest.raises(Refused):
            run.say(wrong)


def test_the_fake_takes_20_lines_and_the_step_after_them_reads_them() -> None:
    steps = [asks("Sure?", why="x"), GIVES]
    run = _fake(*steps).agents.run(_agent(), "Plan")
    for n in range(20):
        run.say(f"line {n}")
    with pytest.raises(Refused) as full:
        run.say("one more")
    assert full.value.code == "too_many_said" and run.said_unread == 20
    assert run.question
    run.answer(run.question, "yes")
    assert run.state == "done" and run.said_unread == 0
    said = [turn.text for turn in run.transcript() if turn.who == "task"]
    assert said == [f"line {n}" for n in range(20)]


def test_the_fake_gives_the_report_that_the_script_makes(tmp_path: Path) -> None:
    run = _fake(makes_report("Old"), makes_report("Week", b"bytes"), GIVES).agents.run(
        _agent(), "Plan"
    )
    [report] = run.files  # the newest alone
    assert report.name == "Week"
    assert report.save(tmp_path).read_bytes() == b"bytes"
    plain = _fake(makes_report("Plain"), GIVES).agents.run(_agent(), "Plan")
    saved = plain.files[0].save(tmp_path).read_bytes()
    assert saved.startswith(b"%PDF-") and saved.rstrip().endswith(b"%%EOF")
    with pytest.raises(AssertionError, match="reports"):
        _fake(makes_report("Week"), GIVES).agents.run(_agent(tools=[]), "Plan")
    assert _fake(GIVES).agents.run(_agent(), "Plan").files == ()
