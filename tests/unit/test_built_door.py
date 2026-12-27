"""What the built door says: a body that came too late, why a line does not hold, a task that
has ended and cannot be looked at for now.
"""

import asyncio
import logging
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from agents import Small
from pydantic import BaseModel
from roof import Roof
from server import Reply, Stub, refusal
from tasks import Tasking, event, snapshot
from test_disk import files, make, run
from test_fake_whole import _agent, _run

from jay_sdk import Agent, AsyncJay, Busy, Jay, JayError, NotReady, tool
from jay_sdk._agent_data import _snapshot
from jay_sdk.abilities import ask_person
from jay_sdk.testing import FakeJay, asks, gives, judges

LATE = refusal(408, "body_too_slow")


def away(seconds: int, many: int = 1) -> list[Reply]:
    body = {"code": "unavailable", "message": "no"}
    return [Reply(503, body, {"Retry-After": str(seconds)})] * many


def test_a_report_that_came_too_late_is_kept_and_stops_no_strict_program(stub: Stub) -> None:
    jay = make(stub, strict=True)
    stub.reply = lambda call: LATE
    run(jay)
    assert len(files(jay, "0*.json")) == 2


def test_a_read_is_asked_again(laptop: Roof) -> None:
    laptop.instead["read"] = [LATE]
    Jay().query("open_orders")
    assert laptop.instead["read"] == []


def test_a_tasks_begin_is_asked_again_with_its_key(door: Tasking) -> None:
    door.instead["agent-runs"] = [LATE]
    Jay().agents.run("planner", "Plan")
    first, second = [call.body for call in door.stub.calls if call.kind.endswith("agent-runs")]
    assert first == second


def test_a_line_says_why_it_does_not_hold(door: Tasking) -> None:
    line = {"field": "a", "check": None, "says": "x"}
    lines = [{**line, "why": "no_source"}, {**line, "why": None}]
    door.snapshots = [snapshot("not_met", unfinished={"output": {}, "lines": lines})]
    run = Jay().agents.run("planner", "Plan")
    with pytest.raises(JayError) as caught:
        _ = run.output
    assert [one.why for one in caught.value.lines] == ["no_source", None]  # type: ignore[attr-defined]
    # a newer word stays a word, and a line kept before the field has none
    older = snapshot("not_met", id="x", unfinished={"output": {}, "lines": [line]})
    older["unfinished"]["lines"].append({**line, "why": "new_word"})
    assert [one.why for one in _snapshot(older).unfinished["lines"]] == [None, "new_word"]  # type: ignore[index]


def test_the_fake_says_why_too(tmp_path: Path) -> None:
    agent = _agent(tmp_path, skills=None, tools=[])
    shape = _run(agent, *[gives({"no": 1})] * 4)
    held = _run(
        agent,
        *[
            step
            for _ in range(4)
            for step in (gives(shape_of_note()), judges("not", "cannot_tell"))
        ],
    )
    for run_, why in ((shape, {"shape", "not_read"}), (held, {"not_held", "cant_tell"})):
        with pytest.raises(JayError) as caught:
            _ = run_.output
        assert {one.why for one in caught.value.lines} == why  # type: ignore[attr-defined]


def shape_of_note() -> Any:
    from test_fake_whole import Note

    return Note("done")


def test_a_task_that_cannot_be_looked_at_is_not_ready_never_failed(door: Tasking) -> None:
    jay = Jay(timeout=1)
    run = jay.agents.run("planner", "Plan")
    door.instead["{id}"] = away(300, 20)
    with pytest.raises(NotReady) as caught:
        jay.agents.get(run.id)
    assert caught.value.run_id == run.id
    door.instead["transcript"] = away(300, 20)
    with pytest.raises(NotReady):
        run.transcript()

    async def read() -> None:
        await AsyncJay(timeout=1).agents.get(run.id)

    with pytest.raises(NotReady):
        asyncio.run(read())


def test_a_wait_outlasts_it_within_its_own_time(door: Tasking) -> None:
    door.snapshots = [snapshot("working")]
    run = Jay(timeout=1).agents.run("planner", "Plan")
    door.snapshots = [snapshot("done")]
    door.instead["{id}"] = away(300, 50)
    with pytest.raises(NotReady):
        run.wait(timeout=0.5)
    door.instead["{id}"] = away(100)  # past the tries of a restart, within the wait
    assert run.wait(timeout=1.5).state == "done"


def test_events_never_end_on_a_task_that_cannot_be_looked_at(door: Tasking) -> None:
    door.snapshots, door.log = [snapshot("working")], [event(1)]
    run = Jay(timeout=1).agents.run("planner", "Plan")
    door.snapshots = [snapshot("done")]
    door.instead["{id}"] = away(300, 50)
    seen: list[int] = []
    with pytest.raises(NotReady):
        for one in run.events(timeout=0.5):
            seen.append(one.n)
    assert seen == [1]


def test_the_words_of_a_busy_file_and_of_no_server(
    door: Tasking, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jay_sdk._query.RETRY_FOR", 0.0)
    one = {"id": "0b9f1f4e-0000-4000-8000-000000000001", "name": "W", "kind": "report"}
    door.snapshots = [snapshot("failed", files=[one], reason="no_server")]
    run = Jay().agents.run("planner", "Plan")
    door.instead["{file}"] = [refusal(503, "busy")]
    with pytest.raises(Busy, match="file is being made"):
        run.files[0].save(tmp_path)
    with pytest.raises(JayError, match="busy for a day"):
        _ = run.output


class Once(BaseModel):
    words: Iterable[str]


@tool(effect="read", returns=())
def look(one: Once) -> str:
    """Looks."""
    return ""


def test_a_hook_that_could_never_see_a_call_is_said_when_it_is_set(
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = Agent("planner", description="P.", instructions="P.", output=Small, tools=[look])
    with caplog.at_level(logging.WARNING):
        agent.before_tool(lambda name, arguments: None)
    assert "look: parameter one" in caplog.text


def test_a_task_that_jay_holds_says_until_when(door: Tasking) -> None:
    until = "2027-01-01T00:00:00+00:00"
    door.snapshots = [snapshot("working", held_until=until)]
    run = Jay(timeout=1).agents.run("planner", "Plan")
    assert run.held_until == datetime(2027, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(NotReady, match=r"Jay holds it until 2027-01-01T00:00:00\+00:00"):
        run.wait(timeout=0)

    async def read() -> None:
        found = await AsyncJay(timeout=1).agents.get(run.id)
        assert found.held_until == run.held_until

    asyncio.run(read())
    door.snapshots = [snapshot("working", held_until=None)]
    with pytest.raises(NotReady) as caught:
        run.wait(timeout=0)
    assert run.held_until is None and "holds it" not in str(caught.value)


def test_the_fake_holds_nothing(tmp_path: Path) -> None:
    agent = _agent(tmp_path, tools=[ask_person("role:lead")], done_when=[], skills=None)
    run = FakeJay().script([asks("Which?", why="x")]).agents.run(agent, "Plan")
    assert run.held_until is None


def test_a_long_retry_after_is_looked_past_within_a_minute(
    door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jay_sdk._ask.LOOK_AGAIN", 0.1, raising=False)
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run("planner", "Plan")
    door.snapshots = [snapshot("done")]
    door.instead["{id}"] = away(3600)
    began = time.monotonic()
    assert run.wait(timeout=15).state == "done"
    assert time.monotonic() - began < 5


def test_events_that_were_read_are_given_before_the_wait(door: Tasking) -> None:
    door.snapshots, door.log = [snapshot("working")], [event(1)]
    run = Jay().agents.run("planner", "Plan")
    door.snapshots = [snapshot("done")]
    door.instead["{id}"] = away(3600, 50)
    began = time.monotonic()
    assert next(iter(run.events(timeout=20))).n == 1
    assert time.monotonic() - began < 5


def test_an_answer_to_a_task_that_cannot_be_looked_at_is_not_ready(door: Tasking) -> None:
    run = Jay(timeout=1).agents.run("planner", "Plan")
    door.instead["{id}"] = away(300, 20)
    with pytest.raises(NotReady):
        run.answer("q-id", "yes")


def test_a_task_that_failed_on_the_companys_rules_says_so(door: Tasking) -> None:
    door.snapshots = [snapshot("failed", reason="policy_refused")]
    with pytest.raises(JayError, match="keep a kind of data"):
        _ = Jay().agents.run("planner", "Plan").output
