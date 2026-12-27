"""`jay machine code` and `jay machine enroll`."""

from __future__ import annotations

import getpass
import re
import sys

from . import _keys
from ._access import NO_LIVE_CODE, Usage, fetch, field, plain, told
from ._errors import Refused
from ._login import NewKey, former_pairing, fresh_sign_in, host_name, need_extra

_CODE = re.compile(r"mach_[0-9a-f]{8}_[A-Za-z0-9_-]{22}")
_FINGERPRINT = re.compile(r"[2-9A-HJ-NP-Z]{5}(-[2-9A-HJ-NP-Z]{5}){3}")


def code(project: str, *, live: bool, run: bool, name: str | None) -> int:
    if sys.stdout is None:
        raise Usage("standard output is closed, so the code would be lost")
    where = told()
    need_extra()
    environment, action = "live" if live else "test", "run" if run else "serve"
    tokens = fresh_sign_in(where)
    said = {
        "project": project,
        "environment": environment,
        "action": action,
        "id_token": tokens.id,
    }
    if name:  # else the server's own, which it sends to `enroll`
        said["name"] = name
    try:
        made = fetch(
            where, "POST", "/sdk/v1/codes", said, bearer=tokens.access, secrets=(tokens.id,)
        )
    except Refused as no:
        if no.code == "limited_reach":
            no.args = (NO_LIVE_CODE,)
        raise
    given = field(made, "code", _CODE.fullmatch)
    meaning = (
        "serves functions, reads nothing; one copy at a time"
        if action == "serve"
        else "reads, asks and gives tasks; up to four copies at a time"
    )
    print(given, flush=True)
    print(
        f"A code that pairs one server of {plain(project)}: {environment}, {action} ({meaning}).\n"
        f"It works once, until {plain(made.get('expires_at'))}. On the server, run "
        "`jay machine enroll` and give it when asked.",
        file=sys.stderr,
    )
    if not live:
        print(
            "A `test` server never gets the company's rows, only made-up ones; real rows need "
            "--live.",
            file=sys.stderr,
        )
    print(
        f"The server works only after {_who_types(environment)} types its fingerprint in Jay.",
        file=sys.stderr,
    )
    return 0


def _who_types(environment: str) -> str:
    # a firm's person may make a test code, and has no page in Jay to type a fingerprint on
    if environment == "live":
        return "an owner of the company"
    return "whoever of the company may make its code"


def _asked_code() -> str:
    """Never an argument: that would stay in the shell's history and in the process list."""
    if sys.stdin is None:  # closed before the command began
        raise Usage("no code was given")
    try:
        given = getpass.getpass("Code: ") if sys.stdin.isatty() else sys.stdin.readline()
    except EOFError:  # Ctrl-D
        given = ""
    except UnicodeError:
        raise Usage("what was given as the code is not text") from None
    given = given.strip()
    if not given:
        raise Usage("no code was given")
    if not _CODE.fullmatch(given):
        raise Usage("that is not a code: a code begins with mach_, as `jay machine code` prints it")
    return given


def enroll(name: str | None) -> int:
    where = told()
    need_extra()
    name = name or host_name()
    former = former_pairing(where[0], name, "server")
    if former and former.machine_id:
        print(
            f"This server is paired already as {name}: its programs use the new key as soon as "
            "it is paired, so the server waits from then until the new fingerprint is typed "
            "in Jay.",
            file=sys.stderr,
        )
    given = _asked_code()
    # the code's public part: the same one gets the same key again, a new one a new key
    part = given[5:13]
    key = NewKey(name, "server", where[0])
    again = key.again if key.again and key.again.code == part else None
    pairing = again or _keys.new(name, "server", where[0])
    pairing.code = part
    public = _keys.public(pairing)
    key.write(pairing)
    try:
        made = fetch(
            where,
            "POST",
            "/sdk/v1/enroll",
            {"code": given, "public_key": public, "name": name},
            secrets=(given,),
        )
        # an answer that cannot be read is a lost one: the code may be spent on this key
        theirs = field(made, "fingerprint", _FINGERPRINT.fullmatch)
        pairing.machine_id = field(made, "machine_id")
        pairing.audience = field(made, "audience")
        pairing.until = field(made, "ends_at")
        environment = field(made, "environment")
    except Refused as no:
        if 400 <= no.status < 500:
            raise
        raise Refused(
            f"{no}. Jay may have paired this server: run the same command again with the same "
            "code, which works for ten minutes from when it was made",
            no.code,
            no.request_id,
            status=no.status,
        ) from None
    mine = _keys.fingerprint(public)
    if theirs != mine:
        kept = " The pairing this server had stays." if key.drop(pairing) else ""
        print(
            f"Jay's fingerprint differs from this server's ({mine}): the key did not arrive as "
            f"it was sent. The new key is removed.{kept} Close the new server in Jay.",
            file=sys.stderr,
        )
        return 1
    key.finish(pairing)
    print(f"This server is paired with Jay as {name}, until {plain(pairing.until)}.")
    print(f"Fingerprint: {mine}")
    print(
        f"It is a {plain(environment)} server: it works after {_who_types(environment)} types "
        "this fingerprint in Jay. Then run `jay doctor` here."
    )
    print(
        "From an outside firm, send the fingerprint to the company, where one of these types it: "
        "it is not a secret."
    )
    print("After that, `jay doctor` shows the name Jay knows this server by.")
    return 0
