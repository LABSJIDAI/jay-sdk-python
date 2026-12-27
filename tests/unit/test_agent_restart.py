"""A task over a restart by `jay dev`, and what a follower is told as things end."""

import asyncio
import logging
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from agents import Small
from cli import until
from paired import pair
from server import Call, Reply, refusal
from tasks import Tasking, event, question, snapshot, waiting
from test_agent_run import START, TASK, _planner

from jay_sdk import (
    Agent,
    AsyncJay,
    Jay,
    JayError,
    NotReady,
    Refused,
    Stopped,
    _agent_async,
    _agent_run,
    _agent_shown,
    _ask,
    _hosting,
    _query,
    _session,
    tool,
)
from jay_sdk._reading import Cut


@pytest.fixture(autouse=True)
def no_host_stays() -> Iterator[None]:
    yield
    for host in list(_hosting._HOSTS.values()):
        host.server.signalled = True
    _hosting._HOSTS.clear()


def test_a_task_that_ended_is_told_so_though_the_serving_died(door: Tasking) -> None:
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run("planner", TASK)

    class Died:
        def check(self) -> None:
            raise JayError("the serving ended", "not_served")

        def __call__(self) -> None:
            pass

    run._release = Died()  # type: ignore[assignment]
    door.snapshots = [snapshot()]
    door.log = [__import__("tasks").event(1, "ended")]
    assert [one.kind for one in run.events()] == ["ended"]


def test_a_wait_of_an_hour_holds_no_request_past_a_reads_wait(
    door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_query, "READ_WAIT", 7.0)
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run("planner", TASK)
    door.snapshots = [snapshot()]
    waits: list[float] = []
    real = _ask._asked

    def asked(*args: Any, **more: Any) -> dict[str, Any]:
        waits.append(more["wait"])
        return real(*args, **more)

    monkeypatch.setattr(_agent_run, "_asked", asked)
    run.wait(timeout=3600)
    assert waits == [7.0]


def _held_back(door: Tasking, monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, ...]:
    """The next declaring of functions waits for the second event; the first says it came."""
    came, go = threading.Event(), threading.Event()
    real = door.tools

    def tools(call: Call) -> Reply:
        if not came.is_set():
            came.set()
            go.wait(10)
        return real(call)

    monkeypatch.setattr(door, "tools", tools)
    return came, go


def _running(jay: Jay, key: str, agent: Any, got: list[Any]) -> threading.Thread:
    thread = threading.Thread(
        target=lambda: got.append(jay.agents.run(agent, TASK, key=key)), daemon=True
    )
    thread.start()
    return thread


def test_a_host_that_starts_slowly_holds_up_no_other(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    pair(door, "one")
    pair(door, "two")
    agent = _planner()
    up = Jay(machine="two")
    first = up.agents.run(agent, TASK, key="a")
    came, go = _held_back(door, monkeypatch)
    got: list[Any] = []
    slow = _running(Jay(machine="one"), "b", agent, got)
    assert came.wait(10)
    second: list[Any] = []
    _running(up, "c", agent, second).join(5)
    released = threading.Thread(target=first._close, daemon=True)
    released.start()
    released.join(5)
    assert second and not released.is_alive() and got == []
    go.set()
    slow.join(10)
    assert got


def test_two_runs_at_one_new_host_start_it_once(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    came, go = _held_back(door, monkeypatch)
    jay, agent = Jay(), _planner()
    got: list[Any] = []
    first = _running(jay, "a", agent, got)
    assert came.wait(10)
    second = _running(jay, "b", agent, got)
    until(lambda: [h for h in _hosting._HOSTS.values() if h.followed == 2])
    second.join(0.5)
    assert got == [] and door.stub.of(START) == []  # the second waits for the start
    go.set()
    first.join(10)
    second.join(10)
    assert len(got) == 2 and door.put.count("tools") == 1 and len(door.stub.of(START)) == 2


def test_jay_stop_while_a_task_is_followed_is_said(
    laptop_door: Tasking, caplog: pytest.LogCaptureFixture
) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    jay = Jay()
    run = jay.agents.run(_planner(), TASK)
    [host] = _hosting._HOSTS.values()
    jay.stop()
    until(lambda: not host.thread.is_alive())
    door.snapshots = [waiting()]
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            with pytest.raises(NotReady):
                run.wait(timeout=0.2)
    assert caplog.text.count("serves the task's functions no more") == 1


def _agent(slug: str = "planner", description: str = "Plans.", body: int = 1) -> Agent[Any]:
    @tool(effect="read", returns=())
    def capacity(line: str) -> int:
        """Hours of a line."""
        return body

    return Agent(
        slug, description=description, instructions="Plan.", tools=[capacity], output=Small
    )


@pytest.fixture
def dev(door: Tasking, monkeypatch: pytest.MonkeyPatch) -> Tasking:
    """A program under `jay dev`; a start of it is one more `run()`."""
    monkeypatch.setenv("JAY_DEV_PID", "4711")
    _restart()
    return door


def _restart() -> None:
    """What a new process has: no key sent yet."""
    _agent_shown._handed.clear()


def _begun(agent: Any, task: str = TASK, key: str | None = None) -> str:
    return Jay().agents._run(agent, task, key, Cut()).id


def test_a_mended_function_goes_on_with_the_task(
    dev: Tasking, capsys: pytest.CaptureFixture[str]
) -> None:
    dev.snapshots = [snapshot("working"), snapshot()]
    dev.log = [event(1, "ended")]
    first = _begun(_agent(body=1))
    _restart()
    again = Jay().agents.run(_agent(body=2), TASK)
    assert again.id == first and len(dev.made) == 1
    assert capsys.readouterr().err.splitlines()[0] == f"jay dev: task {first} goes on"


@pytest.mark.parametrize(
    "other",
    [
        {"agent": _agent(), "task": "other words"},
        {"agent": _agent(description="Plans more.")},
        {"agent": _agent("second")},
    ],
)
def test_other_words_or_another_declaration_are_a_new_task(
    dev: Tasking, other: dict[str, Any]
) -> None:
    dev.snapshots = [snapshot("working")]
    first = _begun(_agent())
    _restart()  # without it the process's own count would tell them apart
    assert _begun(**other) != first
    assert len(dev.stub.of(START)) == 2  # at once, not after Jay refused a used key


def test_tasks_that_ended_are_counted_past(dev: Tasking) -> None:
    dev.snapshots = [snapshot()]
    ids = []
    for _ in range(3):
        _restart()
        ids.append(_begun(_agent()))
    assert len(set(ids)) == 3 and len(dev.stub.of(START)) == 1 + 2 + 3


def test_two_calls_in_one_program_are_two_tasks_and_a_restart_finds_both(dev: Tasking) -> None:
    dev.snapshots = [snapshot("working")]

    def two() -> set[str]:
        _restart()
        got: list[str] = []
        threads = [threading.Thread(target=lambda: got.append(_begun(_agent()))) for _ in "ab"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        return set(got)

    first = two()
    assert len(first) == 2 and two() == first and len(dev.made) == 2


def test_two_gathered_calls_are_two_tasks(dev: Tasking, monkeypatch: pytest.MonkeyPatch) -> None:
    dev.snapshots = [snapshot("working")]
    monkeypatch.setattr(_agent_async, "shown", lambda run, cut=None: run)  # nothing followed

    async def two() -> set[str]:
        _restart()
        jay = AsyncJay()
        runs = await asyncio.gather(*(jay.agents.run(_agent(), TASK) for _ in "ab"))
        return {run.id for run in runs}

    first = asyncio.run(two())
    assert len(first) == 2 and asyncio.run(two()) == first


def test_a_start_that_fails_gives_its_key_back(dev: Tasking) -> None:
    dev.snapshots = [snapshot("working")]
    dev.instead["agent-runs"] = [refusal(403, "project_closed")]
    with pytest.raises(JayError):
        _begun("planner")
    _begun("planner")
    failed, again = [call.body["key"] for call in dev.stub.of(START)]
    assert failed == again


def test_a_key_of_the_packages_that_is_used_is_counted_past(dev: Tasking) -> None:
    dev.snapshots = [snapshot("working")]
    dev.instead["agent-runs"] = [refusal(409, "key_used")]
    _begun("planner")
    used, sent = [call.body["key"] for call in dev.stub.of(START)]
    assert used != sent
    dev.instead["agent-runs"] = [refusal(409, "key_used")]
    with pytest.raises(Refused, match="key"):
        _begun("planner", key="mine")


def test_another_jay_dev_has_another_key(dev: Tasking, monkeypatch: pytest.MonkeyPatch) -> None:
    dev.snapshots = [snapshot("working")]
    first = _begun(_agent())
    monkeypatch.setenv("JAY_DEV_PID", "4712")
    _restart()
    assert _begun(_agent()) != first


def test_a_key_of_the_callers_is_used_as_it_is(dev: Tasking) -> None:
    dev.snapshots = [snapshot()]
    assert _begun(_agent(), key="mine") == _begun(_agent(), key="mine")
    assert [call.body["key"] for call in dev.stub.of(START)] == ["mine", "mine"]


def test_a_host_that_was_never_started_leaves_the_table(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    laptop_door.snapshots = [snapshot("working")]
    real = _hosting._Host.start

    def never(host: Any) -> None:
        monkeypatch.setattr(_hosting._Host, "start", real)
        raise RuntimeError("no thread to be had")

    monkeypatch.setattr(_hosting._Host, "start", never)
    jay, agent = Jay(), _planner()
    with pytest.raises(RuntimeError, match="no thread"):
        jay.agents.run(agent, TASK)
    assert not _hosting._HOSTS
    with jay.agents.run(agent, TASK):
        pass


def test_the_second_caller_of_a_failed_start_is_refused_as_the_first(
    laptop_door: Tasking, monkeypatch: pytest.MonkeyPatch
) -> None:
    came, go = threading.Event(), threading.Event()

    def tools(call: Call) -> Reply:
        came.set()
        go.wait(10)
        return refusal(403, "stopped")

    monkeypatch.setattr(laptop_door, "tools", tools)
    jay, agent = Jay(), _planner()
    failed: list[BaseException] = []

    def run(key: str) -> None:
        try:
            jay.agents.run(agent, TASK, key=key)
        except BaseException as error:
            failed.append(error)

    threads = [threading.Thread(target=run, args=(key,), daemon=True) for key in "ab"]
    threads[0].start()
    assert came.wait(10)
    threads[1].start()
    until(lambda: [h for h in _hosting._HOSTS.values() if h.followed == 2])
    go.set()
    for thread in threads:
        thread.join(10)
    assert [type(error) for error in failed] == [Stopped, Stopped]


def test_a_stop_with_nothing_served_stops_nothing_later(laptop_door: Tasking) -> None:
    laptop_door.snapshots = [snapshot("working")]
    jay = Jay()
    jay.stop()
    with jay.agents.run(_planner(), TASK):
        call = laptop_door.queue("capacity", {"line": "L1"})
        assert laptop_door.ended(call)["outcome"] == "done"


def test_a_stop_before_serve_ends_that_serve_at_once(laptop_door: Tasking) -> None:
    jay = Jay()
    jay.stop()
    [function] = _agent().tools
    serving = threading.Thread(target=jay.serve, kwargs={"tools": [function]}, daemon=True)
    serving.start()
    serving.join(10)
    alive = serving.is_alive()
    jay.stop()  # where it did not end, end it for the next test
    serving.join(10)
    assert not alive


def test_a_closing_host_that_never_started_is_not_waited_for(laptop_door: Tasking) -> None:
    laptop_door.snapshots = [snapshot("working")]
    jay, agent = Jay(), _planner()
    session = _session.of(jay)
    left = _hosting._Host(jay, agent)
    left.closing = True  # released, and not yet out of the table
    _hosting._HOSTS[session] = left
    with jay.agents.run(agent, TASK):
        assert _hosting._HOSTS[session] is not left


def test_jay_dev_says_why_and_what_opens_closed_data(
    dev: Tasking, capsys: pytest.CaptureFixture[str]
) -> None:
    dev.snapshots = [
        waiting({**question(), "why": "No free day on L1"}),
        snapshot("failed", reason="closed_kinds", kinds=["salary"]),
    ]
    dev.log = [event(1, "waits"), event(2, "ended")]
    Jay().agents.run("planner", TASK)
    said = capsys.readouterr().err
    assert "jay dev: why: No free day on L1" in said
    assert "jay dev: Ask the company's owner to open it" in said
