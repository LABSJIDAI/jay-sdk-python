"""Jay's side of an agent's tasks: one for each key, held in memory, `contract/agent_runs.json`."""

import time
import uuid
from typing import Any

from issuer import Issuer
from roof import stamp
from server import Call, Reply, Stub, refusal
from serving import Serving

QUESTION = "SECRET-QUESTION which line?"


def snapshot(state: str = "done", **more: Any) -> dict[str, Any]:
    ended = state in ("done", "not_met", "stopped", "failed")
    return {
        "agent": "planner",
        "digest": "0" * 64,
        "environment": "test",
        "key": "k",
        "state": state,
        "waits_for": None,
        "wait_until": None,
        "held_until": None,
        "reason": None,
        "check": None,
        "question": None,
        "steps": 2,
        "worked_seconds": 3,
        "cost_usd": "0.12",
        "limits": {"steps": 40, "hours": 1, "usd": "2"},
        "output": {"total": "31.5"} if state == "done" else None,
        "unfinished": None,
        "figures": [],
        "kinds": [],
        "last_event": 0,
        "conversation": None,
        "anew": None,
        "files": [],
        "said_unread": 0,
        "created_at": stamp(),
        "ended_at": stamp() if ended else None,
        **more,
    }


def question(choices: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "about": "question",
        "text": QUESTION,
        "choices": list(choices),
        "until": stamp(3600),
    }


def waiting(asked: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
    return snapshot(
        "waiting", waits_for="person", wait_until=stamp(3600), question=asked or question(), **more
    )


def event(n: int, kind: str = "step_ended", **more: Any) -> dict[str, Any]:
    nothing = dict.fromkeys(("step", "name", "milliseconds", "usd", "outcome"))
    return {"n": n, "at": stamp(), "kind": kind, **nothing, **more}


class Tasking(Serving):
    def __init__(self, stub: Stub, issuer: Issuer) -> None:
        super().__init__(stub, issuer)
        self.made: dict[str, str] = {}  # key -> run id
        self.snapshots: list[dict[str, Any]] = [snapshot()]  # one each look, the last stays
        self.log: list[dict[str, Any]] = []  # every event there is
        self.said: dict[str, tuple[Any, Any]] = {}
        self.turns: list[dict[str, Any]] = []
        self.words: dict[str, str] = {}  # key -> task
        self.talks: dict[str, str | None] = {}  # key -> its conversation
        self.asked: dict[str, str | None] = {}  # key -> what it was asked with
        self.lines: dict[str, str] = {}  # id of a line said -> its words
        self.erased: list[str] = []
        self.pdf = b"%PDF-1.4 SECRET-REPORT"

    def now(self) -> dict[str, Any]:
        return self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]

    def of(self, call: Call, **more: Any) -> dict[str, Any]:
        return {**self.now(), "id": call.parts["id"], **more}

    def agent_runs(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        key = call.body["key"]
        reused = key in self.made
        if reused and self.words[key] != call.body["task"]:
            return refusal(409, "key_used")
        self.words[key] = call.body["task"]
        run_id = self.made.setdefault(key, str(uuid.uuid4()))
        asked = call.body.get("conversation")
        if reused and asked not in (self.asked[key], self.talks[key]):
            return refusal(409, "key_used")  # a task of another conversation
        self.asked.setdefault(key, asked)
        talk = self.talks.setdefault(key, str(uuid.uuid4()) if asked == "new" else asked)
        first = {**self.snapshots[0], "id": run_id, "key": key, "conversation": talk}
        return Reply(200 if reused else 202, {"run": first, "reused": reused})

    def run(self, call: Call) -> Reply:  # `GET .../{id}`, as `Roof` names it
        if call.kind.startswith("DELETE"):  # a conversation's
            if call.parts["id"] in self.erased:
                return refusal(404, "conversation_unknown")
            self.erased.append(call.parts["id"])
            return Reply(204)
        return Reply(body=self.of(call))

    def events(self, call: Call) -> Reply:
        after = int(call.query.get("after", "0"))
        state = self.snapshots[0]["state"]  # before the log: an end never outruns its events
        new = [one for one in self.log if one["n"] > after]
        if not new:
            time.sleep(0.02)
        return Reply(body={"events": new[:2], "state": state})

    def transcript(self, call: Call) -> Reply:
        return Reply(body={"turns": self.turns})

    def stop(self, call: Call) -> Reply:
        self.snapshots = [snapshot("stopped")]
        return Reply(body=self.of(call))

    def say(self, call: Call) -> Reply:
        words = self.lines.setdefault(call.body["id"], call.body["words"])
        if words != call.body["words"]:
            return refusal(409, "key_used")
        return Reply(body={"taken": True})

    def file(self, call: Call) -> Reply:
        return Reply(body=self.pdf, headers={"Content-Type": "application/pdf"})

    def answers(self, call: Call) -> Reply:
        asked = self.snapshots[0]["question"]
        if asked and asked["choices"] and call.body.get("choice") not in asked["choices"]:
            return Reply(
                422, {"code": "not_a_choice", "message": "no", "choices": asked["choices"]}
            )
        said = (call.body["choice"], call.body["note"])
        taken = self.said.setdefault(call.body["question_id"], said) == said
        return Reply(body={"taken": taken})
