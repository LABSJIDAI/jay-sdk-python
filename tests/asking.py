"""Jay's side of a question: one run for each key, held in memory."""

import uuid
from typing import Any

from issuer import Issuer
from roof import Roof, stamp
from server import Call, Reply, Stub, refusal

WORDS = "Seventeen orders are late."


def state(outcome: str = "answered", **more: Any) -> dict[str, Any]:
    """A run as the door gives it; the words are there once it succeeded."""
    ended = {"pending": "running", "failed": "failed", "cancelled": "cancelled"}
    at = ended.get(outcome, "succeeded")
    return {
        "state": at,
        "outcome": outcome,
        "code": None,
        "answer": WORDS if at == "succeeded" and outcome != "refused" else None,
        "kinds": [],
        "steps": [],
        "sets": [],
        "created_at": stamp(),
        "ended_at": None if outcome == "pending" else stamp(),
        **more,
    }


def steps(*named: tuple[str, str | None], first: int = 1) -> list[dict[str, Any]]:
    """Steps as the door gives them, numbered from `first`."""
    return [
        {"number": n, "step": step, "tool": tool} for n, (step, tool) in enumerate(named, first)
    ]


def table(rows: list[list[Any]], **more: Any) -> dict[str, Any]:
    return {
        "columns": [
            {"name": "number", "type": "string", "kind": "text"},
            {"name": "total", "type": "decimal", "kind": "money"},
        ],
        "rows": rows,
        "whole": True,
        "why_part": None,
        "next": None,
        "read_at": "2026-12-25T01:00:00+00:00",
        **more,
    }


class Asking(Roof):
    def __init__(self, stub: Stub, issuer: Issuer) -> None:
        super().__init__(stub, issuer)
        self.made: dict[str, tuple[str, str]] = {}  # key -> question, run id
        # what each look at the run gets, the last one stays
        self.states: list[dict[str, Any]] = [state()]
        self.tables: dict[str, list[dict[str, Any]]] = {}  # set -> pages

    def runs(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        key, question = call.headers["idempotency-key"], call.body["question"]
        asked, run_id = self.made.setdefault(key, (question, str(uuid.uuid4())))
        if asked != question:
            return refusal(409, "idempotency_conflict")
        first = self.states[0] if self.states[0]["outcome"] != "pending" else state("pending")
        return Reply(202, {**first, "id": run_id})

    def _now(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        now = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return Reply(body={**now, "id": call.parts["id"]})

    run = _now

    def cancel(self, call: Call) -> Reply:
        self.states = [state("cancelled")]
        return self._now(call)

    def rows(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        pages = self.tables[call.query["set"]]
        return Reply(body=pages[int(call.query.get("after", "0"))])
