"""A pairing's one session in this process: the running copy's token, the calls made with it,
and leaving. `query`, `serve` and `jay call` all go through it, so Jay counts one copy.
"""

from __future__ import annotations

import atexit
import os
import re
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._disk import root
from ._errors import JayError, Refused, Stopped

if TYPE_CHECKING:
    from . import _keys
    from ._client import Jay
    from ._reading import Cut
    from ._serve import _Server

_RENEW_AFTER = 540.0  # a token lives ten minutes
_GOOD_FOR = 590.0
_LEAVE_WAIT = 2.0
_now = time.monotonic


def copy_id() -> str:
    """This process as Jay counts it. `jay dev` gives its child its own, to keep on restarts."""
    # not for a forked child of a process that has one: it is a copy of its own
    given = "" if _COPIES else os.environ.get("JAY_COPY", "")
    made = given if re.fullmatch(r"[A-Za-z0-9_-]{22}", given) else secrets.token_urlsafe(16)
    return _COPIES.setdefault(os.getpid(), made)


@contextmanager
def as_jay_errors() -> Iterator[None]:
    """A key, its file or the extra it needs: the same words, as a `JayError`."""
    from . import _keys

    try:
        yield
    except (_keys.KeyFileError, ImportError, ValueError, RuntimeError) as wrong:
        code = "no_extra" if isinstance(wrong, ImportError) else "key_file"
        raise JayError(str(wrong), code) from None


class Session:
    def __init__(self, folder: Path, address: str, name: str) -> None:
        self.folder, self.address, self.name = folder, address, name
        self._token, self._born = "", 0.0
        self._lock = threading.Lock()
        self._leaves, self._state = 0, threading.Lock()  # `leave` never waits for `_lock`
        self._one = threading.Lock()  # held by the `serve` that runs with this pairing
        self.serving: _Server | None = None  # that `serve`

    @contextmanager
    def alone(self) -> Iterator[None]:
        """Two `serve`s would end each other's token and replace each other's tools."""
        if not self._one.acquire(blocking=False):
            raise RuntimeError(
                "a `serve` of this process runs with this pairing already: "
                "give one `serve` all the tools"
            )
        try:
            yield
        finally:
            self._one.release()

    def token(self, cut: Cut | None = None, *, aside: bool = False) -> str:
        """`aside`: while the old one is still good, do not wait for the new one. A sign of
        life must not be held back by a renewal.
        """
        leaves = self._leaves  # first: a `leave` after this line is seen by the renewal
        token, age = self._token, _now() - self._born
        if token and age < _GOOD_FOR and (age <= _RENEW_AFTER or aside):
            if age > _RENEW_AFTER and not self._lock.locked():
                threading.Thread(
                    target=self._renew_aside, args=(leaves,), name="jay-token", daemon=True
                ).start()
            return token
        return self._renew(cut)

    def _renew_aside(self, leaves: int) -> None:
        with suppress(Exception):  # the one that waits for a token is told why there is none
            self._renew(None, leaves)

    def _renew(self, cut: Cut | None, leaves: int | None = None) -> str:
        """`leaves`: for a renewal aside, how often the session had left when it was begun."""
        from . import _access

        with self._lock, as_jay_errors():
            if not self._token or _now() - self._born > _RENEW_AFTER:
                pairing = _read_pairing(self.folder, self.address, self.name)
                born = _now()
                token = _access.token(pairing, copy_id(), cut)
                with self._state:
                    late = leaves is not None and leaves != self._leaves
                    if not late:
                        self._token, self._born = token, born
                if late:  # it left meanwhile: the place this took is given back
                    self._give_back(token, _LEAVE_WAIT)
            return self._token

    def send(
        self,
        jay: Jay,
        method: str,
        path: str,
        data: bytes | None = None,
        *,
        wait: float,
        cut: Cut | None = None,
        most: int | None = None,
        headers: dict[str, str] | None = None,
        aside: bool = False,
        file: bool = False,
    ) -> dict[str, Any]:
        """One asking: the answer's object; `Refused` or `Stopped` for everything else.

        A token that Jay no longer takes (the machine slept) is renewed once.
        """
        from . import _access
        from ._client import _MAX_ANSWER, call

        sent = dict(headers or {})
        if jay._project:
            sent["Jay-Project"] = jay._project
        if data is not None:
            sent["Content-Type"] = "application/json"
        try:
            for again in (False, True):
                token = self.token(cut, aside=aside)
                answer = call(
                    jay._base + path,
                    method=method,
                    body=data,
                    headers=sent,
                    bearer=token,
                    direct=jay._local,
                    wait=wait,
                    secrets=(token,),
                    max_answer=most or _MAX_ANSWER,
                    cut=cut,
                    file=file,
                )
                if answer.status == 204 and method == "DELETE":
                    return {}
                if answer.status in (200, 202) and answer.body is not None:
                    return answer.body
                no: Refused = _access.refused(answer)
                if no.code != "unauthenticated" or again:
                    break
                with self._lock:
                    if self._token == token:
                        self._token = ""
            raise no
        except Refused as refused:
            if refused.code == "stopped":
                raise Stopped(str(refused), "stopped", refused.request_id) from None
            raise

    def leave(self, wait: float = _LEAVE_WAIT) -> None:
        """Give the place back. A failure is not said: Jay frees it by itself after a while."""
        with self._state:
            self._leaves += 1
            token, self._token = self._token, ""
        if token:
            self._give_back(token, wait)

    def _give_back(self, token: str, wait: float) -> None:
        from ._client import _address, call

        with suppress(Exception):
            base, local = _address(self.address)
            call(
                base + "/sdk/v1/leave",
                method="POST",
                body=b"",
                headers={},
                bearer=token,
                direct=local,
                wait=wait,
                secrets=(token,),
            )


# By process: a forked child is a copy of its own, and never ends its parent's place.
_SESSIONS: dict[tuple[int, Path, str, str], Session] = {}
_COPIES: dict[int, str] = {}
_registering = threading.Lock()


@as_jay_errors()
def of(jay: Jay) -> Session:
    """The session of the pairing that `jay` uses."""
    from . import _keys

    base = jay._base
    folder = root(jay._state_dir)
    name = jay._machine
    if not name:
        found = _keys.names(folder, base)
        if not found:
            _keys.names(folder, base, strict=True)  # a file that is there is named
            raise JayError(
                "this machine is not paired: run `jay login` on a laptop, or "
                "`jay machine enroll` on a server",
                "not_paired",
            )
        if len(found) > 1:
            raise JayError(
                f"several pairings: set JAY_MACHINE or pass machine= ({', '.join(found)})",
                "which_pairing",
            )
        name = found[0]
    jay._machine = name  # the same one for as long as this Jay lives
    pid = os.getpid()
    with _registering:
        if not _SESSIONS:
            atexit.register(_leave)
        return _SESSIONS.setdefault((pid, folder, base, name), Session(folder, base, name))


def _read_pairing(folder: Path, address: str, name: str) -> _keys.Pairing:
    from . import _keys

    pairing = _keys.read(folder, address, name)
    if pairing is None:
        raise JayError(f"there is no pairing named {name}", "not_paired")
    if not pairing.machine_id or not pairing.audience:
        said = f"the pairing {name} was never finished: pair this machine again"
        raise JayError(said, "not_paired")
    return pairing


def _leave() -> None:
    """At the process's end: give its places up."""
    deadline = time.monotonic() + _LEAVE_WAIT
    for (pid, *_), session in list(_SESSIONS.items()):
        left = deadline - time.monotonic()
        if pid == os.getpid() and left > 0:
            session.leave(left)
