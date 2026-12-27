"""Jay's side of a served tool, held in memory: the calls of `contract/calls.json`."""

import gzip
import hashlib
import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from cli import until
from issuer import Issuer
from paired import pair
from roof import Roof
from server import Call, Reply, Stub, refusal

from jay_sdk import Agent, Jay, Tool


def _digest(definition: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()


class Serving(Roof):
    def __init__(self, stub: Stub, issuer: Issuer) -> None:
        super().__init__(stub, issuer)
        self.lock = threading.Condition()
        self.queued: list[dict[str, Any]] = []
        self.given: list[dict[str, Any]] = []  # what a claim has answered with
        self.declared: list[list[dict[str, Any]]] = []  # one for each PUT
        self.digests: dict[str, str] = {}
        self.declared_agents: list[list[dict[str, Any]]] = []  # one for each PUT
        self.agent_digests: dict[str, str] = {}  # slug -> digest
        self.put: list[str] = []  # which declarations came, in order
        self.states: dict[str, str] = {}  # name -> state, else approved
        self.kept: list[list[str]] = []  # the calls each sign of life named
        self.stops: set[str] = set()
        self.ends: list[tuple[str, dict[str, Any]]] = []
        self.sets: dict[str, dict[str, Any]] = {}
        self.taken = True
        self.down = False
        self.hold_rows = threading.Event()
        self.hold_rows.set()
        self.tried: list[tuple[str, dict[str, Any]]] = []
        self.answer: dict[str, Any] = {}  # of `try`
        self.times: dict[str, list[float]] = {}  # route's last word -> when it was asked

    def reply(self, call: Call) -> Reply:
        self.times.setdefault(call.kind.rsplit("/", 1)[-1], []).append(time.monotonic())
        if self.down:
            return refusal(503, "unavailable")
        return super().reply(call)

    def queue(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        seconds: float = 20,
        kind: str = "call",
        digest: str | None = None,
        rows: Sequence[str] = (),
        call_id: str | None = None,
        environment: str = "test",
        agent: str | None = None,
        agent_digest: str | None = "0" * 64,
    ) -> str:
        call_id = call_id or str(uuid.uuid4())
        with self.lock:
            self.queued.append(
                {
                    "call_id": call_id,
                    "claim_id": str(uuid.uuid4()),
                    "kind": kind,
                    "tool": tool,
                    "digest": digest,
                    "arguments": arguments or {},
                    "rows": list(rows),
                    "seconds": seconds,
                    "context": {"run_id": "run-1", "environment": environment, "person": "p-1"},
                    **({"agent": agent} if agent else {}),
                    **({"agent_digest": agent_digest} if agent and agent_digest else {}),
                }
            )
            self.lock.notify_all()
        return call_id

    def agents(self, call: Call) -> Reply:
        self.put.append("agents")
        sent = call.body["agents"]
        self.declared_agents.append(sent)
        answer = []
        for one in sent:
            digest = self.agent_digests[one["slug"]] = _digest(one)
            functions = []
            for function in one["functions"]:
                self.digests[function["name"]] = _digest(function)
                functions.append({"name": function["name"], "digest": _digest(function)})
            state = self.states.get(one["slug"], "approved")
            answer.append(
                {"slug": one["slug"], "digest": digest, "state": state, "functions": functions}
            )
        return Reply(body={"agents": answer})

    def queue_check(
        self, agent: str, name: str, output: object, work: object = None, **more: Any
    ) -> str:
        until(lambda: agent in self.agent_digests)
        digest = self.agent_digests[agent]
        work = work or {"calls": [], "questions": [], "whole": True}
        given = {"output": output, "work": work}
        return self.queue(name, given, kind="check", digest=digest, **more)

    def tools(self, call: Call) -> Reply:
        self.put.append("tools")
        sent = call.body["tools"]
        self.declared.append(sent)
        answer = []
        for one in sent:
            digest = _digest(one)
            self.digests[one["name"]] = digest
            state = self.states.get(one["name"], "approved")
            answer.append({"name": one["name"], "digest": digest, "state": state})
        return Reply(body={"tools": answer})

    def claim(self, call: Call) -> Reply:
        with self.lock:
            self.lock.wait_for(lambda: bool(self.queued), 0.05)
            calls, self.queued = self.queued[: call.body["free"]], self.queued[call.body["free"] :]
            for one in calls:
                one["digest"] = one["digest"] or self.digests.get(one["tool"], "0" * 64)
            self.given += calls
        return Reply(body={"calls": calls})

    def keep(self, call: Call) -> Reply:
        named = [one["call_id"] for one in call.body["calls"]]
        self.kept.append(named)
        return Reply(body={"stop": [one for one in named if one in self.stops]})

    def rows(self, call: Call) -> Reply:
        self.hold_rows.wait(20)
        body = {"sets": self.sets[call.parts["call_id"]]}
        if call.headers.get("accept-encoding") != "gzip":
            return Reply(body=body)
        packed = gzip.compress(json.dumps(body).encode())
        return Reply(body=packed, headers={"Content-Encoding": "gzip"})

    def end(self, call: Call) -> Reply:
        self.ends.append((call.parts["call_id"], call.body))
        return Reply(body={"taken": self.taken})

    def try_(self, call: Call) -> Reply:
        self.tried.append((call.parts["name"], call.body["arguments"]))
        return Reply(body=self.answer)

    def of_call(self, call_id: str) -> list[dict[str, Any]]:
        return [body for one, body in self.ends if one == call_id]

    def ended(self, call_id: str) -> dict[str, Any]:
        """The call's one end, waited for, without its claim."""
        until(lambda: self.of_call(call_id))
        [body] = self.of_call(call_id)
        return {name: value for name, value in body.items() if name != "claim_id"}


def server_pairing(roof: Roof) -> dict[str, Any]:
    return pair(roof, "box", "server", action="serve", environment="test")


@contextmanager
def serving(
    roof: Serving,
    tools: list[Tool[..., Any]],
    make: Callable[[], Jay] = Jay,
    agents: Sequence[Agent[Any]] = (),
) -> Iterator:  # type: ignore[type-arg]
    """`serve` in a thread of its own, stopped at the end. What it raised is raised here."""
    jay = make()
    raised: list[BaseException] = []

    def run() -> None:
        try:
            jay.serve(tools=tools, agents=agents)
        except BaseException as error:
            raised.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield jay, thread, raised
    finally:
        jay.stop()
        thread.join(20)
        assert not thread.is_alive(), "serve did not leave"
    if raised:
        raise raised[0]
