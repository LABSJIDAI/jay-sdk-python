"""`jay login`, and what the commands that pair share."""

from __future__ import annotations

import base64
import json
import os
import shlex
import socket
import sys
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import _access, _keys
from ._access import SAY, Usage, fetch, field, plain, told
from ._disk import root
from ._errors import Refused
from ._sign_in import SignIn, Tokens, sign_in


def need_extra() -> None:
    """Said before anything is asked of anyone."""
    _keys._ed25519()


def base() -> Path:
    try:
        return root(None)
    except RuntimeError:
        raise Usage("there is no home folder: set JAY_STATE_DIR") from None


def host_name() -> str:
    """The host's name, as far as Jay takes a name."""
    allowed = "".join(
        c if c.isascii() and (c.isalnum() or c in "._ -") else "-" for c in socket.gethostname()
    )
    return allowed.lstrip("._ -")[:64] or "machine"


def former_pairing(where: str, name: str, kind: str) -> _keys.Pairing | None:
    """What stands under this name now; one of the other kind, in use, is not written over."""
    former = _keys.read(base(), where, name)
    if former and former.machine_id and former.kind != kind:
        raise Usage(f"{name} is a {former.kind}'s pairing here; give another with --name")
    return former


class NewKey:
    """The key a pairing is asked with. Beside a finished pairing it waits, and takes its
    place only with `finish`; until then that one stays as it is, whatever happens.

    What stands under the name is read at each step: another run may have paired since.
    """

    def __init__(self, name: str, kind: str, where: str) -> None:
        self.name, self.kind, self.where = name, kind, where
        former = self._standing()
        beside = bool(former and former.machine_id)
        found = _keys.read(base(), where, name, waiting=True) if beside else former
        # one that was never answered is sent again; the former's own key is not a new one
        stale = beside and found and former and found.private == former.private
        usable = found and not found.machine_id and found.kind == kind and not stale
        self.again = found if usable else None

    def _standing(self) -> _keys.Pairing | None:
        return former_pairing(self.where, self.name, self.kind)

    def write(self, pairing: _keys.Pairing) -> None:
        former = self._standing()
        _keys.write(base(), pairing, waiting=bool(former and former.machine_id))

    def finish(self, pairing: _keys.Pairing) -> None:
        self._standing()  # the other kind may have taken the name during the call
        _keys.write(base(), pairing)
        _keys.discard(base(), self.where, self.name)

    def drop(self, pairing: _keys.Pairing) -> bool:
        """Remove this key alone; whether another pairing stays under the name."""
        standing = _keys.read(base(), self.where, self.name)
        if standing and standing.private == pairing.private:
            _keys.remove(base(), self.where, self.name)
            return False
        _keys.discard(base(), self.where, self.name)
        return standing is not None


def fresh_sign_in(where: tuple[str, bool]) -> Tokens:
    body = fetch(where, "GET", "/sdk/v1/sign-in")
    said = SignIn(*(field(body, name) for name in ("authorize", "token", "client_id", "scope")))
    print("Sign in to Jay in the browser that opens.", file=sys.stderr, flush=True)
    with _stdout_to_stderr():
        tokens = sign_in(said, open_browser=webbrowser.open)
    _confirm(tokens.id)
    return tokens


def _confirm(id_token: str) -> None:
    """A second user of this computer can read the address the browser was opened at and come
    back with an account of their own: only the person can tell whose sign-in this is.
    """
    who = None
    try:
        part = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        who = claims.get("email") or claims.get("preferred_username") or claims.get("sub")
    except (IndexError, ValueError, AttributeError, RecursionError):
        pass
    print(
        f"The browser signed in as {plain(who) if who else 'an account that gives no name'}.\n"
        "Is that you? [y/N] ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    typed = sys.stdin.readline() if sys.stdin else ""
    if not (sys.stdin and sys.stdin.isatty()):
        print(file=sys.stderr)  # nobody's Enter ended the line
    if typed.strip().lower() not in ("y", "yes"):
        raise Refused(
            "nothing was paired: the sign-in was not confirmed as yours. If that account is "
            "not yours, somebody else on this computer may have taken the sign-in",
            "not_confirmed",
        )


@contextmanager
def _stdout_to_stderr() -> Iterator[None]:
    """A browser may talk on standard output, which may be read for a code alone."""
    if sys.stdout is None:  # closed before the command began
        yield
        return
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


def me(held: str) -> dict[str, Any]:
    said = fetch(_access.address(), "GET", "/sdk/v1/me", bearer=held)
    projects = said.get("projects")
    if (
        not isinstance(said.get("machine"), dict)
        or not isinstance(projects, list)
        or not all(isinstance(one, dict) for one in projects)
    ):
        raise Refused("Jay's answer cannot be used: not who is calling", "bad_answer", status=200)
    return said


def login(name: str | None) -> int:
    where = told()
    need_extra()
    doctor = "jay doctor" if name is None else f"jay doctor --name {shlex.quote(name)}"
    name = name or host_name()
    former_pairing(where[0], name, "laptop")  # refused before anybody signs in
    tokens = fresh_sign_in(where)
    key = NewKey(name, "laptop", where[0])
    pairing = key.again or _keys.new(name, "laptop", where[0])

    def pair() -> dict[str, Any]:
        said = {"public_key": _keys.public(pairing), "name": name, "id_token": tokens.id}
        return fetch(
            where,
            "POST",
            "/sdk/v1/laptops",
            said,
            bearer=tokens.access,
            secrets=(tokens.id,),
        )

    key.write(pairing)
    try:
        made = pair()
    except Refused as no:
        if no.code != "key_known":
            raise
        pairing = _keys.new(name, "laptop", where[0])
        key.write(pairing)
        made = pair()
    pairing.machine_id = field(made, "machine_id")
    pairing.audience = field(made, "audience")
    pairing.until = field(made, "ends_at")
    key.finish(pairing)

    print(f"This laptop is paired with Jay as {name}, until {plain(pairing.until)}.")
    if made.get("replaced"):
        print(f"Replaced the pairing named {name}.")
    try:
        _say_who(me(_access.token(pairing)))
    except Refused as no:
        raise Refused(
            f"this laptop is paired, but who signed in could not be read ({no}); "
            f"`{doctor}` tells who signed in",
            no.code,
            no.request_id,
            status=no.status,
        ) from None
    finally:
        if made.get("waiting") is True:
            print("One more invitation of yours still waits for the yes of that company's owner.")
    return 0


def _say_who(said: dict[str, Any]) -> None:
    person = said.get("person")
    email = person.get("email") if isinstance(person, dict) else None
    print(f"Signed in as {plain(email) if email else 'an account with no e-mail'}.")
    projects = said["projects"]
    for one in projects:
        state = one.get("state")
        line = "{slug}  {name}, {company}, {environment}".format(
            **{key: plain(one.get(key)) for key in ("slug", "name", "company", "environment")}
        )
        if state != "ok":
            line += f": {SAY.get(str(state)) or plain(state)}"
        print(f"  {line}")
    if not projects:
        print(f"  {SAY['no_project']}")
    else:
        print(
            "On a laptop `test` does not mean made-up rows: you read the company's rows you may "
            "see (`jay doctor` says where they are made up)."
        )
