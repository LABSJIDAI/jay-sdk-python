"""`jay doctor`: the checks in order, up to the first that fails.

It needs no more than the package itself to get as far as a pairing.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from . import _access, _keys
from ._access import SAY, Usage, address, ask, plain, refused
from ._client import Answer
from ._errors import Refused
from ._login import base, host_name, me

_PAIR = "run `jay login` on a laptop, or `jay machine enroll` on a server"
_SET_UP = ("bad_address", "no_extra", "key_file", "which_pairing")


@dataclass
class Check:
    name: str
    ok: bool
    code: str
    say: str


class _Wrong(Exception):
    def __init__(self, name: str, code: str, say: str) -> None:
        self.check = Check(name, False, code, say)


def doctor(name: str | None, *, as_json: bool) -> int:
    done: list[Check] = []
    try:
        _look(name, done)
    except _Wrong as wrong:
        done.append(wrong.check)
    ok = all(check.ok for check in done)
    if as_json:
        print(json.dumps({"ok": ok, "checks": [asdict(check) for check in done]}))
    else:
        for check in done:
            mark = "!!" if check.code == "made_up_rows" else "ok" if check.ok else "NO"
            print(f"{mark}  {check.name}: {check.say}")
    return 0 if ok else 2 if done[-1].code in _SET_UP else 1


def _passed(done: list[Check], name: str, say: str, code: str = "ok") -> None:
    done.append(Check(name, True, code, say))


def _look(name: str | None, done: list[Check]) -> None:
    where = _reach(done)
    pairing = _pairing(where[0], name, done)
    if pairing is None:
        return
    try:
        held = _access.token(pairing)
    except _keys.MissingExtra as missing:
        raise _Wrong("machine", "no_extra", str(missing)) from None
    except Refused as no:
        raise _Wrong("machine", no.code, str(no)) from None
    _passed(done, "machine", "Jay takes this machine's proof")
    try:
        said = me(held)
    except Refused as no:
        raise _Wrong("who", no.code, str(no)) from None
    machine, person = said["machine"], said.get("person")
    email = person.get("email") if isinstance(person, dict) else None
    who = f"{plain(machine.get('kind'))} {plain(machine.get('name'))}"
    if email:
        who += f" of {plain(email)}"
    elif machine.get("action"):
        who += f", {plain(machine['action'])}"
    _passed(done, "who", f"{who}, paired until {plain(machine.get('ends_at'))}")
    theirs = plain(machine.get("name"))  # `machine code --name` wins over the server's own
    if machine.get("kind") == "server" and theirs != pairing.name:
        _passed(
            done,
            "name",
            f"Jay shows this server as {theirs}; on this machine the pairing is {pairing.name} "
            "(`JAY_MACHINE`)",
        )
    if not said["projects"]:
        raise _Wrong("project", "no_project", SAY["no_project"])
    for project in said["projects"]:
        _project(project, machine, done)


def _project(project: dict[str, object], machine: dict[str, object], done: list[Check]) -> None:
    state = str(project.get("state"))
    what = "{slug} ({company}), {environment}".format(
        **{key: plain(project.get(key)) for key in ("slug", "company", "environment")}
    )
    last = project.get("licence_last_day")
    until = f"last day {plain(last)}" if last else "no last day"
    if state == "licence_ended":
        raise _Wrong("licence", state, f"{what}: {SAY[state]} ({until})")
    if state != "ok":
        raise _Wrong("project", plain(state), f"{what}: {SAY.get(state) or plain(state)}")
    reads, code = _reads(project, machine)
    _passed(done, "project", f"{what}: open{reads}", code)
    _passed(done, "licence", f"{what}: {until}")


def _reads(project: dict[str, object], machine: dict[str, object]) -> tuple[str, str]:
    """What it reads, after a semicolon (nothing where Jay does not say), and the check's code."""
    if machine.get("action") == "serve":  # Jay says `closed`, whatever the owner did
        return (
            "; this pairing serves functions and reads nothing: to read, pair one with a code "
            "from `jay machine code --run`",
            "ok",
        )
    reading, areas = project.get("reading"), project.get("areas")
    if reading == "closed":
        return "; reading is closed: the company's owner opens it in Jay", "ok"
    if reading not in ("open", "sample") or not isinstance(areas, list):
        return "", "ok"
    named = ", ".join(plain(area) for area in areas)
    if reading == "sample":
        said = "; gets made-up rows alone" + (f" ({named})" if named else "")
        said += ", not the company's"
        if machine.get("kind") == "server" and project.get("environment") == "test":
            said += ": a `test` server stands for nobody; real rows need a `--live` pairing"
        said += "; an agent that names `data`, `queries` or one of Jay's abilities is refused"
        return said, "made_up_rows"
    return f"; reads: {named}" if named else "; nothing is given to it to read yet", "ok"


def _reach(done: list[Check]) -> tuple[str, bool]:
    """The address, TLS and the clock, all from the one call anybody may make."""
    try:
        where = address()
    except Usage as wrong:
        raise _Wrong("address", "bad_address", str(wrong)) from None
    before = time.time()
    answer = ask(where, "GET", "/sdk/v1/sign-in")
    now = datetime.fromtimestamp((before + time.time()) / 2, timezone.utc)
    if answer.status == 0:
        if answer.why.startswith("SSL") or "Certificate" in answer.why:
            _passed(done, "address", f"{where[0]} is there")
            raise _Wrong(
                "tls",
                "tls",
                f"no safe connection ({answer.why}): check this machine's certificates, "
                "its date and any proxy in between",
            )
        raise _Wrong(
            "address",
            "no_answer",
            f"no answer from {where[0]} ({answer.why}): check JAY_BASE_URL and the network",
        )
    _jay(answer, where[0])
    _passed(done, "address", f"Jay answers at {where[0]}")
    plain_http = where[0].startswith("http:")
    _passed(done, "tls", "plain http, on this machine" if plain_http else "the connection is safe")
    _clock(answer.date, now, done)
    return where


def _jay(answer: Answer, url: str) -> None:
    body = answer.body or {}
    if answer.status == 200 and "authorize" in body:
        return
    if answer.status == 503 and body.get("code") == "unavailable":
        return  # no sign-in server is set, which a paired machine does not need
    if isinstance(body.get("code"), str):
        no = refused(answer)
        raise _Wrong("address", no.code, str(no))
    raise _Wrong(
        "address",
        "not_jay",
        f"{url} does not answer as Jay does (status {answer.status}): check JAY_BASE_URL",
    )


def _clock(date: str | None, now: datetime, done: list[Check]) -> None:
    try:
        theirs = parsedate_to_datetime(date or "")
        off = abs(theirs - now)
    except (ValueError, TypeError):  # no date, or one with no zone
        _passed(done, "clock", "Jay gave no time to compare with")
        return
    if off > timedelta(seconds=30):
        times = f"Jay's time {theirs.isoformat()}, this machine's {now.isoformat('T', 'seconds')}"
        raise _Wrong("clock", "clock_off", f"{SAY['clock_off']} ({times})")
    _passed(done, "clock", "this machine's clock agrees with Jay's")


def _pairing(url: str, name: str | None, done: list[Check]) -> _keys.Pairing | None:
    """The one to look at; None where a report key is all there is, and is enough."""
    named = name is not None
    try:
        root = base()
        if name is None:
            found = _keys.names(root, url)
            if not found:  # nothing to use: a file that is there all the same is named
                _keys.names(root, url, strict=True)
            if len(found) > 1 and host_name() not in found:
                raise _Wrong(
                    "pairing",
                    "which_pairing",
                    f"several pairings: name one with --name ({', '.join(found)})",
                )
            name = found[0] if len(found) == 1 else host_name()
        pairing = _keys.read(root, url, name)  # says what `names` leaves out, and why
    except (_keys.KeyFileError, Usage) as wrong:
        raise _Wrong("pairing", "key_file", str(wrong)) from None
    if pairing is None:
        if not named and os.environ.get("JAY_REPORT_KEY", "").strip():
            _passed(
                done,
                "pairing",
                "no pairing; a report key is set, so a program can report "
                "(the key itself is not tried)",
                "report_key",
            )
            return None
        raise _Wrong("pairing", "not_paired", f"this machine is not paired: {_PAIR}")
    if not pairing.machine_id:
        again = "jay login" if pairing.kind == "laptop" else "jay machine enroll"
        said = f"the pairing {name} was never finished: run `{again}` again"
        raise _Wrong("pairing", "unfinished", said)
    _passed(done, "pairing", f"{pairing.kind} pairing {name}")
    return pairing
