"""`jay.agents`: a task, followed, answered, stopped, and its result."""

import asyncio
import logging
import threading
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from agents import Small, made_agent
from cli import until
from issuer import Issuer
from paired import pair
from server import Reply, Stub
from tasks import QUESTION, Tasking, event, question, snapshot, waiting
from test_ask_waiting import locals_of

from jay_sdk import (
    Agent,
    AsyncJay,
    ClosedKinds,
    Jay,
    JayError,
    NotAllowed,
    NotMet,
    NotReady,
    Refused,
    RunFailed,
    RunStopped,
    Worked,
    tool,
)

START = "POST /sdk/v1/agent-runs"
STOP = "POST /sdk/v1/agent-runs/{id}/stop"
ANSWERS = "POST /sdk/v1/agent-runs/{id}/answers"
TASK = "SECRET-TASK plan next week"


def test_a_task_by_its_slug_and_what_is_told_of_it(door: Tasking) -> None:
    run = Jay().agents.run("planner", TASK, key="plan-1")
    assert (run.state, run.steps, run.cost_usd) == ("done", 2, Decimal("0.12"))
    assert run.output == {"total": "31.5"}  # by a slug, as it came
    [start] = door.stub.of(START)
    assert start.body == {"agent": "planner", "key": "plan-1", "task": TASK, "digest": None}
    assert door.declared_agents == []
    assert TASK not in repr(run) and "31.5" not in repr(run)


def test_the_result_is_the_developers_class(door: Tasking) -> None:
    figure = {"path": "total", "value": "31.5", "end": "worked", "set": None, "column": None}
    door.snapshots = [snapshot(figures=[figure])]
    run = Jay().agents.run(made_agent(), TASK)
    assert run.output == Small(Decimal("31.5"))
    assert [(one.path, one.end) for one in run.figures] == [("total", "worked")]


def test_one_key_is_one_task_and_another_task_under_it_is_refused(door: Tasking) -> None:
    jay = Jay()
    first = jay.agents.run("planner", TASK, key="k")
    assert jay.agents.run("planner", TASK, key="k").id == first.id
    with pytest.raises(Refused) as caught:
        jay.agents.run("planner", "other words", key="k")
    assert caught.value.code == "key_used" and "other words" not in locals_of(caught.value)


def test_a_start_whose_answer_is_lost_is_asked_again_under_its_key(door: Tasking) -> None:
    door.lose.add("agent-runs")
    run = Jay().agents.run("planner", TASK)
    sent = [call.body["key"] for call in door.stub.of(START)]
    assert len(sent) == 2 and sent[0] == sent[1] and len(door.made) == 1
    assert run.id == door.made[sent[0]]


def test_a_start_that_is_never_answered_says_its_key(door: Tasking) -> None:
    door.instead["agent-runs"] = [Reply(500, {"code": "internal_error", "message": "no"})]
    with pytest.raises(Refused, match="key=night-1"):
        Jay().agents.run("planner", TASK, key="night-1")


def test_events_go_on_after_a_dropped_line_a_restart_and_in_another_process(
    door: Tasking,
) -> None:
    door.snapshots = [snapshot("working", last_event=0), snapshot(last_event=4)]
    door.log = [event(1, "begun"), event(2, name="capacity"), event(3, "a_new_kind"), event(4)]
    door.instead["events"] = [Reply(502, b""), Reply(503, {"code": "unavailable", "message": "x"})]
    run = Jay().agents.run("planner", TASK)
    door.snapshots = [snapshot(last_event=4)]
    assert [one.n for one in run.events()] == [1, 2, 4]  # an unknown kind is passed over
    assert list(run.events()) == []  # it has seen them
    elsewhere = Jay().agents.get(run.id)
    assert [one.n for one in elsewhere.events(after=1)] == [2, 4]


def test_waiting_for_a_person_is_no_end(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay().agents.run("planner", TASK)
    with pytest.raises(NotReady, match=rf"{run.id}.*waits for person until 2") as caught:
        run.wait(timeout=0.1)
    assert caught.value.run_id == run.id and QUESTION not in locals_of(caught.value)
    assert run.state == "waiting" and run.question is not None
    assert run.question.text == QUESTION and QUESTION not in repr(run.question)
    door.snapshots = [snapshot()]
    assert run.wait().state == "done"


def test_a_question_is_answered_once_with_words_or_one_of_its_choices(door: Tasking) -> None:
    door.snapshots = [waiting()]
    run = Jay().agents.run("planner", TASK)
    assert run.question is not None
    assert run.answer(run.question, "line one") is True
    assert run.answer(run.question.id, "line one") is True  # its reply may have been lost
    assert run.answer(run.question.id, "line two") is False  # answered with something else
    door.snapshots = [waiting(question(("L1", "L2")))]
    other = Jay().agents.get(run.id)
    assert other.question is not None
    with pytest.raises(Refused) as caught:
        other.answer(other.question, "SECRET-L9")
    assert caught.value.code == "not_a_choice"
    assert getattr(caught.value, "choices") == ("L1", "L2")  # noqa: B009
    assert "SECRET-L9" not in locals_of(caught.value) + str(caught.value)
    assert other.answer(other.question, "L2") is True
    sent = [call.body for call in door.stub.of(ANSWERS)]
    assert (sent[0]["note"], sent[0]["choice"]) == ("line one", None)
    assert (sent[-1]["note"], sent[-1]["choice"]) == (None, "L2")


def test_a_question_that_is_closed(door: Tasking) -> None:
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run("planner", TASK)
    door.instead["answers"] = [Reply(404, {"code": "question_unknown", "message": "no"})]
    with pytest.raises(Refused) as caught:
        run.answer("00000000-0000-0000-0000-000000000000", "late")
    assert caught.value.code == "question_unknown"


def test_stop_and_what_output_says_after_it(door: Tasking) -> None:
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run("planner", TASK)
    run.stop()
    assert run.state == "stopped" and len(door.stub.of(STOP)) == 1
    with pytest.raises(RunStopped):
        run.output  # noqa: B018


def test_an_unknown_state_is_still_going_and_an_unknown_reason_is_given(door: Tasking) -> None:
    door.snapshots = [snapshot("pondering")]
    run = Jay().agents.run("planner", TASK)
    with pytest.raises(NotReady):
        run.wait(timeout=0.1)
    door.snapshots = [snapshot("failed", reason="moon_phase")]
    with pytest.raises(RunFailed, match="moon_phase") as caught:
        run.output  # noqa: B018
    assert caught.value.code == "moon_phase" and run.reason == "moon_phase"


def test_output_before_the_end_waits_for_it(door: Tasking) -> None:
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run("planner", TASK)
    got: list[Any] = []
    reader = threading.Thread(target=lambda: got.append(run.output), daemon=True)
    reader.start()
    reader.join(0.2)
    assert got == []
    door.snapshots = [snapshot()]
    reader.join(10)
    assert got == [{"total": "31.5"}]


def test_output_after_a_failure_names_what_may_not_go(door: Tasking) -> None:
    door.snapshots = [snapshot("failed", reason="closed_kinds", kinds=["salary"])]
    with pytest.raises(ClosedKinds, match="salary") as caught:
        Jay().agents.run("planner", TASK).output  # noqa: B018
    assert caught.value.kinds == ("salary",)


def test_not_met_gives_its_lines_without_values_and_the_unfinished_result(
    door: Tasking,
) -> None:
    lines = [
        {"field": "total", "check": None, "says": "SECRET-7 was not found"},
        {"field": None, "check": "holds", "says": "SECRET-SAYS"},
    ]
    door.snapshots = [snapshot("not_met", unfinished={"output": {"total": "7"}, "lines": lines})]
    run = Jay().agents.run(made_agent(), TASK)
    with pytest.raises(NotMet, match=r"total, holds; \.lines holds") as caught:
        run.output  # noqa: B018
    assert [(one.field, one.check) for one in caught.value.lines] == [
        ("total", None),
        (None, "holds"),
    ]
    shown = str(caught.value) + repr(caught.value.lines) + locals_of(caught.value)
    assert "SECRET" not in shown
    assert run.unfinished_output == Small(Decimal("7"))


def test_a_result_that_is_no_longer_kept(door: Tasking) -> None:
    door.snapshots = [snapshot(output=None)]
    with pytest.raises(JayError, match="no longer kept"):
        Jay().agents.run("planner", TASK).output  # noqa: B018


@dataclass
class Changed:
    total: Worked[Decimal]
    days: int


@pytest.mark.parametrize("kind", [Changed, "refuses"])
def test_a_result_that_does_not_fit_the_class_now(door: Tasking, kind: Any) -> None:
    if kind == "refuses":

        @dataclass
        class Positive:
            total: Worked[Decimal]

            def __post_init__(self) -> None:
                raise ValueError(f"{self.total} SECRET-RULE")

        kind = Positive
    door.snapshots = [snapshot(output={"total": "31337"})]
    run = Jay().agents.run(made_agent(kind), TASK)
    with pytest.raises(JayError, match="does not fit") as caught:
        run.output  # noqa: B018
    assert caught.value.code == "result_does_not_fit"
    assert getattr(caught.value, "data") == {"total": "31337"}  # noqa: B009
    shown = str(caught.value) + locals_of(caught.value)
    assert "31337" not in shown and "SECRET" not in shown
    if kind is Changed:
        assert "days" in str(caught.value)


def test_two_tasks_followed_at_once_from_two_threads_and_from_one_loop(door: Tasking) -> None:
    door.log = [event(1, "begun"), event(2)]
    jay = Jay()
    seen: list[list[int]] = []

    def follow(key: str) -> None:
        seen.append([one.n for one in jay.agents.run("planner", TASK, key=key).events()])

    threads = [threading.Thread(target=follow, args=(key,)) for key in "ab"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert seen == [[1, 2], [1, 2]]

    async def work() -> list[Any]:
        async def one(key: str) -> Any:
            run = await AsyncJay().agents.run("planner", TASK, key=key)
            assert [one.n async for one in run.events()] == [1, 2]
            return (await run.wait()).output

        return list(await asyncio.gather(one("c"), one("d")))

    assert asyncio.run(work()) == [{"total": "31.5"}] * 2
    assert len(door.made) == 4


def test_an_async_output_never_waits(door: Tasking) -> None:
    door.snapshots = [snapshot("working")]

    async def work() -> None:
        jay = AsyncJay()
        run = await jay.agents.run("planner", TASK)
        with pytest.raises(RuntimeError, match="await"):
            run.output  # noqa: B018
        with pytest.raises(NotReady):
            await run.wait(timeout=0.1)
        await run.stop()
        with pytest.raises(RunStopped):
            run.output  # noqa: B018
        again = await jay.agents.get(run.id)
        assert again.state == "stopped" and again.id == run.id

    asyncio.run(work())


def test_true_answers_a_calls_question_in_asyncio(door: Tasking) -> None:
    asked = {**question(("yes-word", "no-word")), "about": "call"}
    door.snapshots = [waiting(asked)]

    async def work() -> bool:
        run = await AsyncJay().agents.run("planner", TASK)
        return await run.answer(asked["id"], True)

    assert asyncio.run(work()) is True
    [sent] = door.stub.of(ANSWERS)
    assert sent.body["choice"] == "yes-word"


def test_the_transcript(door: Tasking) -> None:
    door.turns = [{"step": 1, "who": "model", "name": None, "text": "SECRET-TURN"}]
    run = Jay().agents.run("planner", TASK)
    [turn] = run.transcript()
    assert (turn.who, turn.text) == ("model", "SECRET-TURN") and "SECRET" not in repr(turn)
    door.instead["transcript"] = [Reply(403, {"code": "environment_refused", "message": "no"})]
    with pytest.raises(NotAllowed):
        run.transcript()


def test_no_word_of_a_task_or_a_result_is_logged_or_kept_in_an_error(
    door: Tasking, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    door.snapshots = [waiting(output=None)]
    run = Jay().agents.run("planner", TASK)
    door.instead["{id}"] = [Reply(200, {**waiting(), "id": run.id, "steps": "many"})]
    door.stub.violations.clear()
    with pytest.raises(Refused) as caught:
        run.wait(timeout=1)
    door.stub.violations.clear()  # that answer breaks the contract on purpose
    assert "SECRET" not in locals_of(caught.value) + caplog.text + repr(run)


@tool(effect="read", returns=())
def capacity(line: str) -> int:
    """Hours of a line."""
    return 8


def _planner() -> Agent[Small]:
    return Agent(
        "planner", description="Plans.", instructions="Plan.", tools=[capacity], output=Small
    )


def test_an_agent_object_in_test_is_served_while_it_is_followed(laptop_door: Tasking) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    run = Jay().agents.run(_planner(), TASK)
    assert door.put == ["tools", "agents"]  # before the task was begun
    assert door.declared[0] == []  # the chat is offered nothing
    call = door.queue("capacity", {"line": "L1"})
    assert door.ended(call) == {"outcome": "done", "result": 8}
    assert door.left == []
    door.snapshots = [snapshot()]
    assert run.output == Small(Decimal("31.5"))
    until(lambda: door.left)  # it ended, so the serving ended
    assert not [one for one in threading.enumerate() if one.name == "jay-serve" and one.is_alive()]


def test_leaving_the_with_ends_the_serving_and_not_the_task(laptop_door: Tasking) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    jay = Jay()
    planner = _planner()
    with jay.agents.run(planner, TASK, key="a"):
        with jay.agents.run(planner, TASK, key="b"):
            assert door.put.count("agents") == 1  # one serving for both
        assert door.left == []
    assert len(door.left) == 1 and door.stub.of(STOP) == []


@pytest.mark.parametrize("given", ["slug", "server"])
def test_a_slug_or_a_server_serves_nothing(
    stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch, given: str
) -> None:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    door = Tasking(stub, issuer)
    if given == "slug":
        pair(door)
    else:
        pair(door, "box", "server", action="run", environment="test")
    Jay().agents.run("planner" if given == "slug" else _planner(), TASK)
    assert door.put == []


def test_a_serving_that_is_refused_begins_no_task(laptop_door: Tasking) -> None:
    laptop_door.instead["agents"] = [Reply(403, {"code": "project_closed", "message": "no"})]
    with pytest.raises(NotAllowed):
        Jay().agents.run(_planner(), TASK)
    assert laptop_door.stub.of(START) == []


def test_a_stop_while_a_function_runs(laptop_door: Tasking) -> None:
    door = laptop_door
    door.snapshots = [snapshot("working")]
    running, go = threading.Event(), threading.Event()

    @tool(effect="read", returns=())
    def slow() -> int:
        """Takes long."""
        running.set()
        go.wait(20)
        return 1

    planner = Agent(
        "planner", description="Plans.", instructions="Plan.", tools=[slow], output=Small
    )
    with Jay().agents.run(planner, TASK) as run:
        call = door.queue("slow")
        assert running.wait(10)
        door.snapshots = [snapshot("stopped")]
        run.stop()
        assert door.of_call(call) == []  # asking to stop does not wait for the function
        threading.Timer(0.3, go.set).start()
        with pytest.raises(RunStopped):
            run.output  # noqa: B018  # the serving ends with it, after what runs has ended
        assert door.ended(call)["outcome"] == "done"  # what ran is still told
    until(lambda: door.left)


@pytest.mark.parametrize("reason", ["model_refused", "going_round", "check_broke"])
def test_every_way_to_fail_is_said_in_words(door: Tasking, reason: str) -> None:
    door.snapshots = [snapshot("failed", reason=reason)]
    with pytest.raises(RunFailed, match=rf"failed \({reason}\): \w") as caught:
        Jay().agents.run("planner", TASK).output  # noqa: B018
    assert caught.value.code == reason


@pytest.mark.parametrize("kinds", [["salary"], []])
def test_closed_data_says_what_to_do(door: Tasking, kinds: list[str]) -> None:
    door.snapshots = [snapshot("failed", reason="closed_kinds", kinds=kinds)]
    with pytest.raises(ClosedKinds, match=r"owner to open it on the project's page.*`jay dev`"):
        Jay().agents.run("planner", TASK).output  # noqa: B018


def test_events_of_every_form_are_read_after_the_end_too(door: Tasking) -> None:
    door.log = [
        event(1, "begun"),
        event(2, "step_ended", name="model", usd="0.01", outcome="no_reply"),
        event(3, "step_begun", step=1),
        event(4, "step_ended", step=1, outcome="going_round"),
        event(5, "ended"),
        event(6, "step_ended", usd="0.02", outcome="not_kept"),
    ]
    got = list(Jay().agents.run("planner", TASK).events())
    assert [(one.n, one.step, one.outcome) for one in got][1::2] == [
        (2, None, "no_reply"),
        (4, 1, "going_round"),
        (6, None, "not_kept"),
    ]


def test_a_question_says_why_it_is_asked(door: Tasking) -> None:
    door.snapshots = [waiting({**question(), "why": "SECRET-WHY"})]
    asked = Jay().agents.run("planner", TASK).question
    assert asked and asked.why == "SECRET-WHY" and "SECRET" not in repr(asked)


def test_a_broken_check_is_named(door: Tasking) -> None:
    limits = {"steps": 40, "hours": 1.5, "usd": "2"}
    door.snapshots = [
        snapshot("failed", reason="check_broke", check="one_stop_a_day", key=None, limits=limits)
    ]
    run = Jay().agents.run("planner", TASK)
    assert run.check == "one_stop_a_day"
    with pytest.raises(RunFailed, match="the check one_stop_a_day of the agent"):
        run.output  # noqa: B018

    async def go() -> None:
        run = await AsyncJay().agents.run("planner", TASK)
        assert run.check == "one_stop_a_day"

    asyncio.run(go())


def test_a_word_the_package_does_not_know_stops_nothing(door: Tasking) -> None:
    door.log = [
        event(1, "begun"),
        event(2, "goes_on", outcome="held"),
        event(3, "step_ended", step=1, outcome="a_new_word"),
        event(4, "a_new_kind"),
        event(5, "ended"),
    ]
    run = Jay().agents.run("planner", TASK).wait(timeout=20)
    assert [one.outcome for one in run.events(after=0)] == [None, "held", "a_new_word", None]


@pytest.mark.parametrize(
    "field, words",
    [("task", "1 to 8,000 characters"), ("note", "1 to 1,000 characters"), ("digest", "value")],
)
def test_a_value_jay_does_not_take_is_not_called_a_new_field(
    door: Tasking, field: str, words: str
) -> None:
    body = {"code": "invalid_request", "message": "no", "field": field}
    door.instead["agent-runs"] = [Reply(422, body)]
    with pytest.raises(Refused) as caught:
        Jay().agents.run("planner", TASK)
    said = str(caught.value)
    assert words in said and f"({field})" in said and "older" not in said


@pytest.mark.parametrize(
    "status, code, words",
    [
        (429, "too_many_waiting", "this machine's in `test`"),
        (409, "not_served", "has not declared it"),
        (409, "key_used", "its words, its person or its machine"),
    ],
)
def test_a_start_refused_says_why(door: Tasking, status: int, code: str, words: str) -> None:
    door.instead["agent-runs"] = [Reply(status, {"code": code, "message": "no"})]
    with pytest.raises(Refused, match=words):
        Jay().agents.run("planner", TASK)
