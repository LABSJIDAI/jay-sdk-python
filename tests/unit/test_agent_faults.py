"""Where a task cannot be served, followed or shown, it is said."""

import asyncio
import io
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from agents import Small
from cli import until
from server import Reply
from tasks import Tasking, event, snapshot, waiting
from test_agent_run import START, STOP, TASK, _planner

from jay_sdk import (
    Agent,
    AsyncJay,
    Jay,
    JayError,
    NotMet,
    NotReady,
    Stopped,
    _agent_run,
    _dev,
    _hosting,
    tool,
)


@pytest.fixture(autouse=True)
def no_host_stays() -> Iterator[None]:
    yield
    for host in list(_hosting._HOSTS.values()):
        host.server.signalled = True
    _hosting._HOSTS.clear()


def _refusal(status: int, code: str) -> Reply:
    return Reply(status, {"code": code, "message": "no"})


def test_a_serving_that_dies_is_said_where_the_task_is_followed(laptop_door: Tasking) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run(_planner(), TASK)
    door.instead["claim"] = [_refusal(403, "machine_closed")]
    with pytest.raises(JayError, match="closed in Jay"):
        run.wait(timeout=8)
    assert not isinstance(sys.exc_info()[1], NotReady)
    with pytest.raises(JayError) as caught:
        list(run.events())
    assert caught.value.code == "machine_closed"


def test_a_stopped_company_is_said_as_it_is_at_the_start(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_hosting, "DECLARE_WAIT", 6.0)
    laptop_door.instead["tools"] = [_refusal(403, "stopped")] * 3
    began = time.monotonic()
    with pytest.raises(Stopped):
        Jay().agents.run(_planner(), TASK)
    assert time.monotonic() - began < 3 and laptop_door.stub.of(START) == []


def test_an_agent_that_is_refused_is_not_kept(laptop_door: Tasking) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    jay = Jay()
    with jay.agents.run(_planner(), TASK, key="a"):
        other = Agent("other", description="P.", instructions="P.", output=Small)
        door.instead["agents"] = [_refusal(403, "project_closed")]
        with pytest.raises(JayError):
            jay.agents.run(other, TASK, key="b")
        [host] = _hosting._HOSTS.values()
        assert [one.slug for one in host.server.agents] == ["planner"]


def test_a_dead_serving_is_not_used_again(laptop_door: Tasking) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    jay = Jay()
    jay.agents.run(_planner(), TASK, key="a")
    [dead] = _hosting._HOSTS.values()
    door.instead["claim"] = [_refusal(403, "machine_closed")]
    until(lambda: not dead.thread.is_alive())
    with jay.agents.run(_planner(), TASK, key="b"):
        [host] = _hosting._HOSTS.values()
        assert host is not dead and host.thread.is_alive()


def test_the_next_task_waits_for_the_serving_that_is_closing(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_hosting, "SEND_WAIT", 0.2)
    door = laptop_door
    door.snapshots = [snapshot("working")]
    running, go = threading.Event(), threading.Event()

    @tool(effect="read", returns=())
    def slow() -> int:
        """Takes long."""
        running.set()
        go.wait(20)
        return 1

    agent = Agent("planner", description="P.", instructions="P.", tools=[slow], output=Small)
    jay = Jay()
    first = jay.agents.run(agent, TASK, key="a")
    door.queue("slow")
    assert running.wait(10)
    first._close()  # past the wait: the function still runs
    got: list[Any] = []
    second = threading.Thread(
        target=lambda: got.append(jay.agents.run(agent, TASK, key="b")), daemon=True
    )
    second.start()
    time.sleep(0.5)
    assert got == [] and _hosting._lock.acquire(timeout=1)  # it waits, and holds nothing
    _hosting._lock.release()
    go.set()
    second.join(10)
    [host] = _hosting._HOSTS.values()
    assert got and host.thread.is_alive()


def test_a_serve_without_the_agent_is_said_in_words(laptop_door: Tasking) -> None:
    door = laptop_door
    jay = Jay()

    @tool(effect="read", returns=())
    def other() -> int:
        """Another."""
        return 1

    serving = threading.Thread(target=jay.serve, kwargs={"tools": [other]}, daemon=True)
    serving.start()
    until(lambda: door.put)
    try:
        with pytest.raises(JayError, match="serve") as caught:
            jay.agents.run(_planner(), TASK)
        assert caught.value.code == "not_served" and door.stub.of(START) == []
    finally:
        jay.stop()
        serving.join(10)


def test_a_wait_leaves_no_deadline_behind(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay().agents.run("planner", TASK)
    with pytest.raises(NotReady):
        run.wait(timeout=0)
    asked: list[str] = []
    real = run._look

    def look(cut: Any, path: Any, take: Any, deadline: float) -> bool:
        asked.append(path(25))
        assert deadline == float("inf")
        return real(cut, path, take, deadline)

    run._look = look  # type: ignore[method-assign]
    door.log = [event(1, "ended")]
    door.snapshots = [snapshot()]
    assert [one.kind for one in run.events()] == ["ended"] and asked


def test_wait_and_events_at_once(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay().agents.run("planner", TASK)
    got: list[str] = []
    follow = threading.Thread(target=lambda: got.extend(e.kind for e in run.events()), daemon=True)
    follow.start()
    with pytest.raises(NotReady):
        run.wait(timeout=0.3)
    assert follow.is_alive()  # its own wait ended nothing of the other's
    door.log = [event(1, "ended")]
    door.snapshots = [snapshot()]
    follow.join(10)
    assert got == ["ended"]


def test_the_first_look_of_a_wait_obeys_its_time(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay().agents.run("planner", TASK)
    door.silent.add("{id}")
    began = time.monotonic()
    with pytest.raises(NotReady):
        run.wait(timeout=0.5)
    assert time.monotonic() - began < 5


@pytest.mark.parametrize("by", ["slug", "agent"])
def test_a_value_in_a_field_of_not_met_reaches_no_message(door: Tasking, by: str) -> None:
    line = {"field": "totals.SECRET-CUSTOMER", "check": None, "says": "no"}
    door.snapshots = [snapshot("not_met", unfinished={"output": {}, "lines": [line]})]

    @__import__("dataclasses").dataclass
    class Totals:
        totals: dict[str, int]

    agent = Agent("planner", description="P.", instructions="P.", output=Totals)
    run = Jay().agents.run(agent if by == "agent" else "planner", TASK)
    with pytest.raises(NotMet) as caught:
        run.output  # noqa: B018
    assert "totals.*" in str(caught.value) and "SECRET" not in str(caught.value)
    assert "SECRET" not in repr(caught.value.lines)


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _under_dev(monkeypatch: pytest.MonkeyPatch, typed: str, terminal: bool = True) -> None:
    monkeypatch.setenv("JAY_DEV_PID", str(os.getpid()))
    stdin = _Terminal(typed) if terminal else io.StringIO(typed)
    monkeypatch.setattr(sys, "stdin", stdin)


def _asked_once(door: Tasking) -> None:
    door.log = [event(1, "waits"), event(2, "ended")]
    door.snapshots = [waiting(), snapshot()]


@pytest.mark.parametrize("terminal", [True, False])
def test_dev_asks_at_a_terminal_alone_and_says_id_and_cost(
    door: Tasking,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    terminal: bool,
) -> None:
    _under_dev(monkeypatch, "\n\nL1\n", terminal)
    _asked_once(door)
    run = Jay().agents.run("planner", TASK)
    said = capsys.readouterr().err
    assert run.id in said.splitlines()[0] and "0.12" in said.splitlines()[-1]
    sent = door.stub.of("POST /sdk/v1/agent-runs/{id}/answers")
    assert [one.body["note"] for one in sent] == (["L1"] if terminal else [])


def test_dev_says_that_an_answer_was_not_taken(
    door: Tasking, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _under_dev(monkeypatch, "L1\n")
    door.instead["answers"] = [Reply(body={"taken": False})]
    _asked_once(door)
    Jay().agents.run("planner", TASK)
    assert "not taken" in capsys.readouterr().err


def test_ctrl_c_at_a_question_says_the_task_still_waits(
    door: Tasking, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _under_dev(monkeypatch, "")

    def pressed() -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(sys.stdin, "readline", pressed)
    _asked_once(door)
    with pytest.raises(KeyboardInterrupt):
        Jay().agents.run("planner", TASK)
    said = capsys.readouterr().err
    assert "still waits in Jay" in said and ".stop()" in said and door.stub.of(STOP) == []


@pytest.mark.parametrize("dev", [True, False])
def test_a_cancelled_async_run_gives_its_serving_back(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch, dev: bool
) -> None:
    door = laptop_door
    if dev:
        _under_dev(monkeypatch, "")
    else:
        door.instead["agent-runs"] = []
        real = _agent_run.Agents._run

        def late(*args: Any) -> Any:
            made = real(*args)
            time.sleep(0.5)
            return made

        monkeypatch.setattr(_agent_run.Agents, "_run", late)
    door.snapshots = [waiting()]
    door.log = [event(1, "begun")]

    async def main() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(AsyncJay().agents.run(_planner(), TASK), 0.3)
        deadline = time.monotonic() + 5
        while (not door.left or _hosting._HOSTS) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)

    asyncio.run(main())
    assert door.left and not _hosting._HOSTS


def test_a_missing_instructions_file_is_watched_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = tmp_path / "watch"
    monkeypatch.setenv("JAY_DEV_WATCH", str(listed))
    with pytest.raises(JayError):
        Agent("planner", description="P.", instructions=tmp_path / "how.md", output=Small)
    assert listed.exists() and _dev._edited(listed) == []
    (tmp_path / "how.md").write_text("Plan.", encoding="utf-8")
    assert [path for path, _ in _dev._edited(listed)] == [str(tmp_path / "how.md")]
