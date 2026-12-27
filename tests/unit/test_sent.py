"""What the package sends, held against the table "What Jay sees" in `docs/behaviour.md`.

The package is walked through its calls against the stand-in Jay. Every header, path, query
and body field that arrives must stand in `SENT`, beside the words of the row that names it,
and every field a contract lets the package send must have been sent.
"""

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from asking import Asking, state, table
from cli import signs_in, types, until
from issuer import Issuer
from paired import pair
from pydantic import BaseModel, Field
from roof import page, param, project, query, unb64
from server import KEY, ROUTES, Call, Stub, good
from serving import serving
from tasks import Tasking, event, snapshot, waiting

from jay_sdk import (
    Agent,
    Jay,
    Limits,
    Rows,
    TryAgain,
    Work,
    Worked,
    __version__,
    _ask,
    _serve,
    _session,
    tool,
)
from jay_sdk._cli import main
from jay_sdk._login import host_name
from jay_sdk.abilities import ask_person, data, reports

ROOT = Path(__file__).parents[2]
# what HTTP itself puts there, saying nothing of the program's
TRANSPORT = {"host", "content-length", "content-type", "accept-encoding", "connection", "accept"}

# the words of a row (its first cell) -> what it names, as "route: field field; route: field"
SENT = {
    "The package's version": "every: User-Agent",
    "The report key, or a ten-minute token": "every: Authorization",
    "The project's name or id": "every: Jay-Project",
    "The program's name, the run's id": (
        "POST programs/{program}/runs: path.program run_id started_at"
    ),
    "How it ended": (
        "POST programs/{program}/runs/{run_id}/end: path.program path.run_id outcome ended_at "
        "started_at"
    ),
    "Your note and your cost": (
        "POST programs/{program}/runs/{run_id}/end: told told.note told.cost_usd"
    ),
    "Client id, scope": (
        "sign-in authorize: response_type client_id redirect_uri scope state code_challenge "
        "code_challenge_method prompt; "
        "sign-in token: grant_type code redirect_uri client_id code_verifier"
    ),
    "The two tokens of your sign-in": "POST laptops: id_token; POST codes: id_token",
    "The pairing's public key": "POST laptops: public_key name; POST enroll: public_key name",
    "The project, `test` or `live`": "POST codes: project environment action name",
    "The code, typed on the server": "POST enroll: code",
    "A signed proof": (
        "POST token: assertion copy assertion.alg assertion.typ assertion.iss assertion.sub "
        "assertion.aud assertion.jti assertion.iat assertion.exp"
    ),
    "The query's key": "POST queries/{key}/read: path.key params system after",
    "Your question and its key": (
        "POST runs: question Idempotency-Key; GET runs/{id}: path.id wait seen; "
        "GET runs/{id}/rows: path.id set after; POST runs/{id}/cancel: path.id"
    ),
    "Of each tool": (
        "PUT tools: tools tools.name tools.title tools.description tools.input_schema "
        "tools.output_schema tools.effect tools.returns tools.seconds tools.at_once tools.rows"
    ),
    "`Field(description=)` and a model class's docstring": (
        "schema: type properties required description default enum items anyOf format "
        "additionalProperties"
    ),
    "Of each agent": (
        "PUT agents: agents agents.slug agents.title agents.description agents.instructions "
        "agents.functions agents.abilities agents.ask_first agents.output_schema agents.kinds "
        "agents.limits agents.model agents.effort agents.done_when agents.skills "
        "agents.conversations agents.checks agents.hooks"
    ),
    "How many calls the server can take": (
        "POST calls/claim: free; POST calls/keep: calls calls.call_id calls.claim_id; "
        "GET calls/{call_id}/rows: path.call_id claim_id"
    ),
    "A function's whole result": (
        "POST calls/{call_id}/end: path.call_id claim_id outcome result error"
    ),
    "The tool's name and the values you typed": "POST tools/{name}/try: path.name arguments",
    "The task's words": "POST agent-runs: agent key task digest conversation",
    "Your answer to a question": (
        "GET agent-runs/{id}: path.id; GET agent-runs/{id}/events: path.id after wait; "
        "GET agent-runs/{id}/transcript: path.id; POST agent-runs/{id}/stop: path.id; "
        "POST agent-runs/{id}/answers: path.id question_id choice note; "
        "POST agent-runs/{id}/said: path.id id words; "
        "GET agent-runs/{id}/files/{file}: path.id path.file format lang; "
        "DELETE agent-conversations/{id}: path.id"
    ),
}
# calls whose row says they send nothing of their own
BARE = {"GET sign-in", "GET me", "GET queries", "POST leave"}
# of the contracts, not the package's to send
NEVER = {"GET runs"}


def _short(route: str) -> str:
    return route.replace("/sdk/v1/", "")


def _schema_words(schema: Any) -> set[str]:
    """The keywords of a shape, the marks and the names a class chose left aside."""
    if not isinstance(schema, dict):
        return set()
    found = {key for key in schema if not key.startswith("x-jay-")}
    inner = [*schema.get("properties", {}).values(), *schema.get("anyOf", [])]
    inner += [schema.get("items"), schema.get("additionalProperties")]
    for one in inner:
        found |= _schema_words(one)
    return found


def _seen(call: Call) -> set[str]:
    if call.kind in ("start", "end"):
        route = "POST programs/{program}/runs" + ("/{run_id}/end" if call.kind == "end" else "")
        parts = ["program", *(["run_id"] if call.kind == "end" else [])]
    else:
        route, parts = _short(call.kind), list(call.parts)
    fields = {f"path.{name}" for name in parts} | set(call.query)
    names = {"authorization": "Authorization", "user-agent": "User-Agent",
             "jay-project": "Jay-Project", "idempotency-key": "Idempotency-Key"}  # fmt: skip
    headers = {names.get(name, name) for name in call.headers if name not in TRANSPORT}
    body = json.loads(call.raw) if call.raw else {}
    schemas: set[str] = set()
    for key, value in body.items():
        fields.add(key)
        if key == "told":
            fields |= {f"told.{name}" for name in value}
        if key == "calls" and value:
            fields |= {f"calls.{name}" for one in value for name in one}
        if key in ("tools", "agents"):
            for one in value:
                fields |= {f"{key}.{name}" for name in one}
                for made in (one, *one.get("functions", [])):
                    for side in ("input_schema", "output_schema"):
                        schemas |= _schema_words(made.get(side))
    if "assertion" in body:
        head, claims, _ = body["assertion"].split(".")
        said = {**json.loads(unb64(head)), **json.loads(unb64(claims))}
        fields |= {f"assertion.{name}" for name in said}
    every = {f"every: {name}" for name in headers & {"User-Agent", "Authorization", "Jay-Project"}}
    own = headers - {"User-Agent", "Authorization", "Jay-Project"}
    found = every | {f"{route}: {name}" for name in fields | own}
    found |= {f"schema: {word}" for word in schemas}
    return found | ({route} if not (fields | own) else set())


def _named() -> set[str]:
    found: set[str] = set()
    for said in SENT.values():
        for group in said.split("; "):
            route, names = group.split(": ")
            found |= {f"{route}: {name}" for name in names.split()}
    return found


@dataclass
class Late:
    days: Worked[Decimal]


class Order(BaseModel):
    """An order, as the program knows it."""

    number: str = Field(description="The order's number")


@tool(effect="read", returns=(), at_once=2, seconds=20, title="Hours")
def hours(
    orders: Rows,
    day: Annotated[date, "The day"] = date(2027, 1, 1),
    tags: list[Literal["a", "b"]] | None = None,
) -> Order:
    """Hours that orders need."""
    return Order(number="A-1")


def _planner(tmp_path: Path) -> Agent[Late]:
    (tmp_path / "skills" / "one").mkdir(parents=True)
    skill = "---\nname: one\ndescription: How.\n---\n\nDo it so.\n"
    (tmp_path / "skills" / "one" / "SKILL.md").write_text(skill, "utf-8")
    planner = Agent(
        "planner",
        description="Plans.",
        instructions="Plan.",
        tools=[hours, data, ask_person("role:lead"), reports],
        output=Late,
        ask_first=[hours],
        kinds=("cost_margin",),
        limits=Limits(steps=10, hours=1, usd=1),
        title="Planner",
        model="fast",
        effort="low",
        done_when=["Each day has a number."],
        skills=tmp_path / "skills",
        conversations=True,
    )

    @planner.check
    def whole(late: Late, work: Work) -> None:
        """Every day counts."""
        raise TryAgain("Count again")

    @planner.before_tool
    def seen(name: str, arguments: Any) -> None:
        pass

    return planner


def _sign_in_fields(issuer: Issuer) -> set[str]:
    assert all(set(one) <= TRANSPORT | {"user-agent"} for one in issuer.headers)
    found = {f"sign-in authorize: {name}" for one in issuer.asked for name in one}
    return found | {f"sign-in token: {name}" for one in issuer.forms for name in one}


def test_everything_that_leaves_is_named_on_the_page(
    stub: Stub,
    issuer: Issuer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    monkeypatch.setattr(_ask, "PACE", 0.01)
    monkeypatch.setattr(_serve, "KEEP_EVERY", 0.05)

    # a report
    stub.reply = good
    with Jay(report_key=KEY).track("billing__night", run_id="r1") as run:
        run.note("done")
        run.cost(usd="0.10")

    # signing in, a code, a server's pairing
    door = Tasking(stub, issuer)
    door.projects = [project()]
    signs_in(monkeypatch, issuer)
    assert main(["login"]) == 0
    capsys.readouterr()
    assert main(["machine", "code", "--project", "billing", "--name", "build-box", "--run"]) == 0
    types(monkeypatch, capsys.readouterr().out.strip())
    assert main(["machine", "enroll", "--name", "enrolled"]) == 0

    # reads
    pair(door, "box", "server", action="run", environment="test")
    jay = Jay(machine="box", project="billing")
    door.listed = [query(params=[param("day", "date")])]
    jay.queries()
    door.pages = [page(next="more"), page()]
    jay.query("open_orders", system="erp", params={"day": "2027-01-01"}).rows()

    # a question
    asking = Asking(stub, issuer)
    asking.machines, asking.tokens, asking.projects = door.machines, door.tokens, door.projects
    asking.states = [state("pending"), state(sets=[{"n": 1, "rows": 2}])]
    asking.tables = {"1": [table([["A-1", "1"]], next="1"), table([["A-2", "2"]])]}
    asked = jay.ask("How many?")
    assert asked.answer
    asked.rows()
    asking.states = [state("pending")]
    jay.ask("How many more?").cancel()

    # a task, followed and spoken to
    door.stub.reply = door.reply
    asked_of = {"id": "0b9f1f4e-0000-4000-8000-000000000001", "name": "Week", "kind": "report"}
    door.snapshots = [waiting(files=[asked_of]), snapshot(files=[asked_of])]
    door.log = [event(1), event(2, "ended")]
    talk = jay.agents.conversation("planner")
    task = talk.run("Plan", key="k1")
    assert task.question is not None
    task.say("Also Friday")
    task.answer(task.question, "yes")
    list(task.events())
    task.transcript()
    task.files[0].save(tmp_path, format="pdf", lang="en")
    task.stop()
    talk.erase()

    # serving: a call with rows, a check, and `jay call`
    pair(door, "served", "server", action="serve", environment="test")
    planner = _planner(tmp_path)
    door.hold_rows.clear()
    with serving(door, [hours], lambda: Jay(machine="served"), [planner]):
        until(lambda: "planner" in door.agent_digests)
        digest = door.agent_digests["planner"]
        call_id = door.queue("hours", rows=["orders"], agent="planner", agent_digest=digest)
        door.sets[call_id] = {"orders": {"columns": [], "rows": []}}
        until(lambda: door.kept)  # a sign of life while the call is held
        door.hold_rows.set()
        assert door.ended(call_id)["outcome"] == "done"
        door.ended(door.queue_check("planner", "whole", {"days": "1"}))
    door.answer = {"outcome": "done", "error": None, "digest": "0" * 64, "result": 1,
                   "milliseconds": 1}  # fmt: skip
    assert main(["call", "hours", "{}", "--name", host_name()]) == 0

    _session._leave()  # what the process does at its end

    sent = _sign_in_fields(issuer)
    for call in stub.calls:
        sent |= _seen(call)
        assert call.headers["user-agent"] == f"jay-sdk-python/{__version__}"
    named = _named()
    assert sent - named - BARE == set(), "sent and not named on the page"
    assert named - sent == set(), "named and not seen: the walk or the list is behind"
    assert sent & BARE == BARE

    # every route of the contracts, and every field of its body, was walked
    walked = {_short(call.kind) for call in stub.calls}
    assert {_short(route) for route in ROUTES} - NEVER <= walked
    for route, said in ROUTES.items():
        for name in (said.get("body") or {}).get("properties", {}):
            assert f"{_short(route)}: {name}" in sent, (route, name)
    assert {"start", "end"} <= walked  # the report's two, of `sdk-v1.json`

    # and the page has each row
    seen_page = (ROOT / "docs" / "behaviour.md").read_text(encoding="utf-8")
    seen_page = seen_page.split("## What Jay sees")[1].split("\n## ")[0]
    cells = [line.split("|")[1] for line in seen_page.splitlines() if line.startswith("| ")]
    for words in SENT:
        assert [c for c in cells if words in re.sub(r"\*\*", "", c)], f"no row says: {words}"
