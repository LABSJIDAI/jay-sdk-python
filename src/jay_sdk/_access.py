"""Jay's door for laptops and servers: one call, what a refusal says, and a token.

The shapes are in `contract/access.json`.
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable
from typing import Any

from . import _keys
from ._client import Answer, _address, _named, call
from ._errors import (
    Busy,
    ClosedKinds,
    InvalidArguments,
    NotAllowed,
    QueryUnknown,
    Refused,
    WhichProject,
    WhichSystem,
)
from ._reading import Cut

WAIT = 20.0  # seconds a person waits for one call
_CODE = re.compile(r"[a-z_]{1,64}")
_TOKEN = re.compile(r"jmt_[0-9a-f]{12}_[A-Za-z0-9_-]{22,64}")
_TIME = re.compile(r"[0-9T:.+Z-]{10,40}")

# One sentence for each code of the contract.
SAY = {
    "unauthenticated": "Jay does not take this proof; sign in or pair again",
    "sign_in_again": "the sign-in is more than five minutes old; run the command again",
    "no_project": "no open project names you; somebody of your company adds you to a project",
    "too_many_laptops": "you have five laptops paired; close one in Jay first",
    "key_known": "Jay knows this key already; run the command again",
    "not_on_project": "you are on no project by that name or id",
    "which_project": "several projects fit; name one by its id:",
    "project_closed": "the project is closed",
    "sdk_off": "the SDK is switched off for the company",
    "licence_ended": "the licence has ended",
    "machine_closed": "this pairing was closed in Jay (by hand, by age or disuse, or because "
    "whoever made its code may no longer pair it); somebody who may pairs it again, and for an "
    "outside firm's person the firm's licence must run first",
    "environment_refused": "you may not pair for `live`: an owner of the company does it, or "
    "lets you once you are on the project",
    # a paired server's; `machine code` has its own
    "limited_reach": "whoever paired this server now sees only a part of the company's data; it "
    "works again when they see all of it",
    "too_many_machines": "the licence has no place for one more server or project: whoever "
    "manages the company frees one in Jay, or Jidai Labs gives a larger licence",
    "code_refused": "the code is not taken: unknown, wrong, used or ended; make a new one",
    "clock_off": "this machine's clock is wrong; set it, then try again",
    "machine_waiting": "waiting for its fingerprint to be typed in Jay: for `live` by the "
    "company's owner, for `test` by whoever of the company may make its code; from an outside "
    "firm, send it to the company",
    "invitation_waiting": "you are invited, and the company's owner has not said yes yet: ask "
    "the owner, then run the same command again",
    "another_copy": "another copy is running with this pairing, and one runs at a time",
    "payload_too_large": "Jay found the request too large",
    "body_too_slow": "the request did not arrive in time at Jay; check the connection",
    "invalid_request": "Jay could not read the request; Jay and jay-sdk may not be of one age",
    "too_many_requests": "too many calls; wait a minute and try again",
    "internal_error": "Jay failed; try again, and tell Jidai Labs if it stays",
    "unavailable": "Jay cannot do this now; try again later",
    "stopped": "the company has stopped its programs",
    "call_unknown": "Jay has no such call for this machine",
    "tool_unknown": "this laptop declared no tool of that name",
    "not_served": "this laptop has not declared it, or has not asked for work in the last minute: "
    "start `jay dev`",
    "agent_unknown": "the project has no such agent, or it is stopped",
    "agent_run_unknown": "Jay has no such task of this program",
    "question_unknown": "the task has no such question for this program",
    "key_used": "the key stands for another task (its words, its person or its machine are not "
    "these, or its conversation): give a new key",
    "conversations_not_held": "the agent was not declared with conversations=True: add it to "
    "Agent(...); in `live` the owner approves the agent again",
    "conversation_unknown": "Jay has no such conversation for this caller (erased, over its 30 "
    "days or the company's shorter period, or another's): begin one with "
    "jay.agents.conversation(agent)",
    "conversation_busy": "a task of this conversation has not ended: wait for it, answer it or "
    "stop it",
    "ability_off": "the company has not switched on or set up an ability the agent uses; ask "
    "the company's owner, or declare the agent without it:",
    "task_ended": "the task has ended and reads nothing more: give a new task",
    "too_many_said": "a task takes 20 lines: wait for it to end and give a new one",
    "file_unknown": "the task has no such file: look at run.files again",
    "file_not_made": "Jay could not make the file: try again, or ask for another format",
    "not_approved": "the company's owner has not approved this agent",
    "too_many_waiting": "50 tasks wait already: the project's in `live`, this machine's in `test`",
    "too_many_agents": "a project has 10 agents at most",
    "not_a_choice": "that is not one of the question's choices",
    "ability_unknown": "an agent uses an ability Jay does not have",
    "function_unknown": "an agent names a function it does not have",
    "limit_refused": "Jay does not take an agent's limits",
    "arguments_refused": "the tool refuses an argument",
    "too_many_tools": "a project has 20 tools at most",
    "name_taken": "a tool's name is taken already",
    "name_refused": "Jay does not take a tool's name",
    "effect_missing": "a tool does not say its effect",
    "effect_refused": "a tool can only read",
    "returns_missing": "a tool does not say which kinds of data it returns",
    "unknown_kind": "a tool returns a kind of data Jay does not know",
    "words_missing": "a tool does not say what it does",
    "words_refused": "Jay does not take a tool's description",
    "too_long": "a tool's words are too long",
    "too_large": "a tool's definition is too large",
    "shape_refused": "Jay does not take the shape of a tool's values",
    "action_refused": "this machine was paired for the other of `serve` and `run`: a program "
    "that reads, asks or gives tasks needs a pairing made with `--run`; one that serves functions "
    "needs one made without it",
    "query_unknown": "the project has no such query; `jay.queries()` lists what it may read, "
    "and is empty until the company's owner has opened reading",
    "which_system": "say which system to read this query on, with system=:",
    "invalid_arguments": "a value is missing, unknown or of another type (types: `jay.queries()`):",
    "closed_kinds": "these kinds of data may not go to this project:",
    "held_by_rule": "the company's scan held back these kinds of data:",
    "whole_rows_not_said": "this system limits rows by person, and the company's owner has not "
    "said that the project reads all of them",
    "busy": "too much of the project runs or waits already; wait a moment",
    "scan_window": "the night's scan holds the source",
    "held": "the company or Jidai has paused reads",
    "source_slow": "the source did not answer in time",
    "source_refused": "the company's system refuses this query and will refuse it again, so "
    "trying again does not help: whoever approved the query in Jay has to look at it",
    "invalid_after": "Jay gave no such page",
    "reading_closed": "the company's owner has not opened reading for the project",
    "needs_real_data": "this machine or person gets made-up rows, and a question or a report "
    "needs real ones; in a test use jay_sdk.testing.FakeJay",
    "sum_not_set": "the company's owner has not set the project's monthly sum",
    "idempotency_conflict": "the key stands for another question",
    "project_budget": "the project's sum for the day or the month is spent",
    "run_unknown": "Jay has no such run of this caller",
    "run_not_ended": "the run has not ended",
    "set_unknown": "the run has no such set",
}
# A field Jay names, its own shapes apart: the package checks what it sends before it sends it.
_OLDER = (
    "this Jay may be older than this jay-sdk and does not know a field it was sent: have Jay "
    "updated, or install an earlier jay-sdk"
)
_TITLE = (
    "Jay does not take a title: it needs a Latin letter or a digit, and no words that give orders"
)
_OWN_SHAPES = ("input_schema", "output_schema")
# The fields of a task's calls that every Jay knows: refused for one of them, it is the value.
_VALUES = {
    "task": "a task is 1 to 8,000 characters, not blank",
    "note": "an answer is 1 to 1,000 characters, not blank",
    "words": "a line said to a task is 1 to 2,000 characters, not blank",
    **dict.fromkeys(
        ("agent", "key", "digest", "question_id", "choice"), "Jay does not take this value"
    ),
}
_CLASS: dict[str, type[Refused]] = {
    "query_unknown": QueryUnknown,
    "which_system": WhichSystem,
    "which_project": WhichProject,
    "invalid_arguments": InvalidArguments,
    "closed_kinds": ClosedKinds,
    "held_by_rule": ClosedKinds,
    **dict.fromkeys(
        (
            "another_copy",
            "busy",
            "conversation_busy",
            "too_many_requests",
            "scan_window",
            "held",
            "project_budget",
        ),
        Busy,
    ),
    **dict.fromkeys(
        (
            "ability_off",
            "action_refused",
            "environment_refused",
            "licence_ended",
            "machine_closed",
            "machine_waiting",
            "needs_real_data",
            "not_on_project",
            "project_closed",
            "reading_closed",
            "sdk_off",
            "sum_not_set",
            "whole_rows_not_said",
        ),
        NotAllowed,
    ),
}


NO_LIVE_CODE = (
    "you see only a part of the company's data, so you cannot make a code for `live`; the owner "
    "does, or a colleague who sees all of it and may pair for `live`"
)


class Usage(Exception):
    """The command was used or set up wrongly."""


def address() -> tuple[str, bool]:
    """Jay's address (`JAY_BASE_URL`, else the public one), and whether it is this machine's own."""
    try:
        return _address(_named())
    except ValueError as wrong:
        raise Usage(str(wrong)) from None


def told() -> tuple[str, bool]:
    """`address`, said to the person at the command."""
    where = address()
    print(f"jay: Jay's address is {where[0]}", file=sys.stderr, flush=True)
    return where


def plain(text: object) -> str:
    """A word of the server's, fit for a terminal: nothing in it moves the cursor."""
    return "".join(c if c.isprintable() else "?" for c in str(text))[:200]


def ask(
    where: tuple[str, bool],
    method: str,
    path: str,
    body: dict[str, str] | None = None,
    *,
    bearer: str | None = None,
    secrets: tuple[str, ...] = (),
    cut: Cut | None = None,
) -> Answer:
    """One call, whatever comes of it. `secrets` are never taken back as a request's id."""
    base, local = where
    return call(
        base + path,
        method=method,
        body=None if body is None else json.dumps(body).encode(),
        headers={} if body is None else {"Content-Type": "application/json"},
        bearer=bearer,
        direct=local,
        wait=WAIT,
        secrets=(*secrets, *([bearer] if bearer else [])),
        cut=cut,
    )


def fetch(
    where: tuple[str, bool],
    method: str,
    path: str,
    body: dict[str, str] | None = None,
    *,
    bearer: str | None = None,
    secrets: tuple[str, ...] = (),
    cut: Cut | None = None,
) -> dict[str, Any]:
    """The answer's object; `Refused` for everything else."""
    answer = ask(where, method, path, body, bearer=bearer, secrets=secrets, cut=cut)
    if answer.status == 204:
        return {}
    if answer.status == 200 and answer.body is not None:
        return answer.body
    raise refused(answer)


def refused(answer: Answer) -> Refused:
    if answer.status == 0:
        return Refused(f"no answer from Jay ({answer.why})", "no_answer")
    body = answer.body or {}
    code = body.get("code")
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        code = ""
    ident = f" (request {answer.request_id})" if answer.request_id else ""
    more: dict[str, Any] = {}
    if code in SAY:
        said = SAY[code]
        if code == "clock_off":
            times = [str(body.get(name, "")) for name in ("jay_time", "machine_time")]
            if all(_TIME.fullmatch(at) for at in times):
                said += f" (Jay's time {times[0]}, this machine's {times[1]})"
        elif code == "which_project":
            said += _listed(body.get("projects"))
            listed = body.get("projects")
            more["projects"] = _texts(
                [p.get("id") for p in listed if isinstance(p, dict)]
                if isinstance(listed, list)
                else []
            )
        elif code == "which_system":
            more["systems"] = _texts(body.get("systems"))
            said += " " + ", ".join(more["systems"])
        elif code in ("closed_kinds", "held_by_rule"):
            more["kinds"] = _texts(body.get("kinds"))
            said += " " + ", ".join(more["kinds"])
        elif code == "ability_off":
            more["ability"] = plain(body.get("ability", ""))
            said += " " + more["ability"]
        elif code == "not_a_choice":
            listed = body.get("choices")
            more["choices"] = tuple(listed) if isinstance(listed, list) else ()
        elif code == "invalid_arguments":
            more["parameter"] = plain(body.get("parameter", ""))
            said += " " + more["parameter"]
        elif code == "project_budget":
            until = str(body.get("until", ""))
            if _TIME.fullmatch(until):
                said += f"; it begins again at {until}"
        elif code == "internal_error":
            said += ident
        if answer.retry_after is not None and _CLASS.get(code) is Busy:
            said += f"; try again in {answer.retry_after} seconds"
        if isinstance(body.get("field"), str):
            last = body["field"].rsplit(".", 1)[-1]
            if code == "invalid_request" and body["field"] in _VALUES:
                said = _VALUES[body["field"]]
            elif code in ("shape_refused", "invalid_request") and last not in _OWN_SHAPES:
                said = _OLDER
            elif last == "title" and code in ("words_missing", "words_refused"):
                said = _TITLE
            said += f" ({plain(body['field'])})"
    elif code:
        said = f"Jay refused: {code}{ident}"
    else:
        said = f"Jay's answer cannot be used (status {answer.status}){ident}"
    kind = _CLASS.get(code, Refused)
    no = kind(said, code or "bad_answer", answer.request_id, status=answer.status)
    for name, value in {**more, "retry_after": answer.retry_after}.items():
        setattr(no, name, value)
    return no


def _texts(given: object) -> tuple[str, ...]:
    return tuple(plain(one) for one in given) if isinstance(given, list) else ()


def _listed(projects: object) -> str:
    if not isinstance(projects, list):
        return ""
    return "".join(
        "\n  {id}  {slug}  {name} ({company})".format(
            **{key: plain(one.get(key, "")) for key in ("id", "slug", "name", "company")}
        )
        for one in projects
        if isinstance(one, dict)
    )


def field(body: dict[str, Any], name: str, right: Callable[[str], object] = bool) -> str:
    """A text of an answer that the command goes on to use."""
    value = body.get(name)
    if not isinstance(value, str) or not right(value):
        raise Refused(f"Jay's answer cannot be used: no {name}", "bad_answer", status=200)
    return value


def token(pairing: _keys.Pairing, copy: str | None = None, cut: Cut | None = None) -> str:
    """A ten-minute token, kept in the process alone. With `copy` it is that running copy's and
    holds a place; without it, it is to look with (`me` alone) and holds none.
    """
    base, local = _address(pairing.address)
    proof = _keys.assertion(pairing, time.time())
    said = {"assertion": proof} if copy is None else {"assertion": proof, "copy": copy}
    try:
        body = fetch((base, local), "POST", "/sdk/v1/token", said, secrets=(proof,), cut=cut)
    except Refused as no:
        if no.code == "machine_waiting":
            no.args = (f"{no}: {_keys.fingerprint(_keys.public(pairing))}",)
        elif no.code == "another_copy":
            no.args = (f"{no} (the pairing {pairing.name})",)
        raise
    return field(body, "token", _TOKEN.fullmatch)
