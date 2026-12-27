"""Settings, and the one way the package calls out."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import signal
import socket
import sys
import threading
import time
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPMessage, HTTPResponse
from typing import IO, TYPE_CHECKING, Any, NoReturn
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    AbstractHTTPHandler,
    HTTPHandler,
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from ._disk import Disk, cannot, folder_for, root
from ._reading import NO_TRACK_KEY, Cut, Reading, Serving, Unshown, UnshownBytes
from ._track import Run, Tracked, holds, wait_for

__version__ = "0.1.0"

_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_MAX_ANSWER = 65536


@dataclass(frozen=True)
class Answer:
    status: int = 0  # 0: no answer in time
    body: dict[str, Any] | None = None  # None: not a JSON object
    request_id: str | None = None
    why: str = "no answer in time"  # for `status` 0: the error's class, never its text
    date: str | None = None  # the `Date` header, the server's clock
    retry_after: int | None = None  # seconds, where the server says when to try again


class _NoRedirect(HTTPRedirectHandler):
    """Following a redirect would carry the key to another address."""

    def redirect_request(
        self, req: Request, fp: IO[bytes], code: int, msg: str, headers: HTTPMessage, newurl: str
    ) -> None:
        return None


class _Line:
    """The one connection of a call, held from outside its thread, so that a late call can be
    cut off in whatever phase it is: whoever waits on the connection gets its end at once.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self.late = False

    def hold(self, sock: socket.socket) -> None:
        with self._lock:
            if self._sock is None:  # the first is the raw one; TLS wraps it later
                # XNU signals the whole process for a write to a dead socket, past a thread's
                # mask. This is SO_NOSIGPIPE, which `socket` does not name.
                if sys.platform == "darwin":
                    with suppress(OSError):
                        sock.setsockopt(socket.SOL_SOCKET, 0x1022, 1)
                self._sock = sock.dup()  # shutting a duplicate down ends the connection itself
                if self.late:
                    self._shut()

    def cut(self) -> None:
        with self._lock:
            self.late = True
            self._shut()

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                self._sock.close()

    def _shut(self) -> None:
        if self._sock is not None:
            with suppress(OSError):
                self._sock.shutdown(socket.SHUT_RDWR)


class _Held(HTTPConnection):
    """Shows its socket to its line once TCP stands: before a proxy's tunnel and before TLS."""

    line: _Line

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name == "sock" and value is not None:
            self.line.hold(value)

    def connect(self) -> None:
        super().connect()
        # 3.10 takes a tunnel cut off for the end of its headers and goes on to TLS, where it
        # leaves the dead socket open. Stop here, with the socket still the connection's own.
        if self.line.late:
            raise TimeoutError


class _Holding(AbstractHTTPHandler):
    """urllib's own handler, with a connection that its line holds."""

    line: _Line

    def do_open(self, http_class: Any, req: Request, **options: Any) -> HTTPResponse:
        held = _Held if http_class is HTTPConnection else _HeldTLS

        def connection(host: str, **more: Any) -> HTTPConnection:
            made = held(host, **more)
            made.line = self.line
            return made

        return super().do_open(connection, req, **options)


class _HTTP(_Holding, HTTPHandler):
    pass


_HANDLERS: list[type[_Holding]] = [_HTTP]

# A Python built without `ssl` has neither of the two these stand on.
if TYPE_CHECKING or hasattr(http.client, "HTTPSConnection"):
    from http.client import HTTPSConnection
    from urllib.request import HTTPSHandler

    class _HeldTLS(HTTPSConnection, _Held):
        pass

    class _HTTPS(_Holding, HTTPSHandler):
        pass

    _HANDLERS.append(_HTTPS)


DEFAULT_URL = "https://api.labsjidai.com"


def _named(base_url: str | None = None) -> str:
    """The address given, else the one in `JAY_BASE_URL`, else Jay's public one."""
    given = (base_url or "").strip() or os.environ.get("JAY_BASE_URL", "").strip()
    return given or DEFAULT_URL


def _address(base_url: str) -> tuple[str, bool]:
    """The address without a trailing slash, and whether it is this machine's own."""
    # The value is never repeated: a key put in the wrong variable would be printed.
    wrong = ValueError(
        "base_url (JAY_BASE_URL) must be an https address, or http on localhost, "
        "with no user name, query or fragment"
    )
    # urlsplit and urllib read these differently, so the checked host might not be the called one.
    if not re.fullmatch(r"[!-~]+", base_url) or any(c in base_url for c in "\\?#"):
        raise wrong
    try:
        parts = urlsplit(base_url)
        _ = parts.port  # raises for a port that is no number
    except ValueError:
        raise wrong from None
    local = parts.hostname in _LOOPBACK
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise wrong
    if "@" in parts.netloc or "%" in parts.netloc or (parts.scheme == "http" and not local):
        raise wrong
    return base_url.rstrip("/"), local


class Jay(Reading, Serving):
    """A connection to Jay. Make one and use it for every run."""

    def __init__(
        self,
        *,
        report_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 2.0,
        strict: bool = False,
        state_dir: str | os.PathLike[str] | None = None,
        machine: str | None = None,
        project: str | None = None,
    ) -> None:
        key = (report_key or os.environ.get("JAY_REPORT_KEY", "")).strip()
        machine = (machine or os.environ.get("JAY_MACHINE", "")).strip()
        # http.client would put the whole header, key and all, into its own error.
        if key and not re.fullmatch(r"[!-~]+", key):
            raise ValueError("report_key (JAY_REPORT_KEY) has a space or a character no key has")
        if not (math.isfinite(timeout) and 0 < timeout <= 3600):
            raise ValueError("timeout is in seconds, above 0 and at most 3600")
        self._key = Unshown(key)  # a traceback kept with its locals does not print it
        self._base, self._local = _address(_named(base_url))
        self._set_up_reading(key, machine, project, state_dir)
        self._set_up_serving()
        self._timeout = float(timeout)
        self._strict = strict
        # `jrp_<prefix>_<secret>`. A key of another shape keeps nothing on disk: there is no
        # part of it that is surely no secret.
        parts = re.fullmatch(r"jrp_([^_]+)_(.+)", key)
        self._secret = Unshown(parts[2]) if parts else self._key
        self._disk: Disk | None = None
        if parts:
            try:
                self._disk = Disk(folder_for(root(state_dir), self._base, parts[1]))
            except Exception as failure:
                cannot(type(failure).__name__)

    def _holds_key(self, text: str) -> bool:
        """Whether `text` has the key in it, or its secret."""
        return holds(text, self._key, self._secret)

    def __reduce__(self) -> NoReturn:
        # Pickled, or copied, the key would lie in clear wherever the bytes go.
        raise TypeError(
            "a Jay holds its report key and is not pickled or copied: make one in each process"
        )

    def __repr__(self) -> str:
        return f"Jay(base_url={self._base!r}, timeout={self._timeout}, strict={self._strict})"

    def track(self, program: str, *, run_id: str | None = None) -> AbstractContextManager[Run]:
        """Report the block as one run of `program`; raises `Stopped` before it if Jay asks."""
        if not self._key:  # no stop could be heard, so the work does not begin
            raise ValueError(NO_TRACK_KEY)
        return Tracked(self, program, run_id)

    def _post(self, path: str, payload: dict[str, Any], wait: float | None = None) -> Answer:
        """One report, waited for `timeout` seconds in all, or `wait` if that is less."""
        try:
            body = json.dumps(payload).encode()
        except Exception as failure:
            return Answer(why=_why(failure))
        return call(
            self._base + path,
            method="POST",
            body=body,
            headers={"Content-Type": "application/json"},
            bearer=self._key,
            direct=self._local,
            wait=self._timeout if wait is None else min(wait, self._timeout),
            secrets=self._secrets(),
        )

    def _secrets(self) -> tuple[str, ...]:
        """The key, and its secret where that is long enough to be told from a word."""
        return (self._key, self._secret) if len(self._secret) >= 8 else (self._key,)

    def _safe(self, text: object) -> str | None:
        """A short word of the server's, fit for a log: never the key, sent back or not."""
        return _word(text, self._secrets())


def call(
    url: str,
    *,
    method: str,
    body: bytes | None,
    headers: dict[str, str],
    bearer: str | None,
    direct: bool,
    wait: float,
    secrets: tuple[str, ...],
    max_answer: int = _MAX_ANSWER,
    cut: Cut | None = None,
    file: bool = False,
) -> Answer:
    """The package's one way out to the network, waited for `wait` seconds in all.

    A socket timeout bounds neither a name look-up nor an answer that trickles, so the call
    runs in a daemon thread, and its connection is shut down when it is late. A name look-up
    that hangs is open to nobody's hand.

    `direct` passes every proxy by; a request id that has one of `secrets` in it is dropped.
    With `file` the body of a 200 is not read as JSON: it is given whole, as `{"file": bytes}`.
    """
    request = (url, method, body, headers, bearer, direct)
    answers: list[Answer] = []
    line = _Line()
    if cut is not None:
        cut.hold(line)
    args = (request, wait, secrets, line, answers, max_answer, file)
    thread = threading.Thread(target=_exchange, args=args, name="jay-sdk", daemon=True)
    try:
        thread.start()
        wait_for(thread, wait)
    finally:  # late, or the program's own Ctrl-C or alarm: nothing of the call is left
        answer = answers[0] if answers else None
        if answer is None:
            line.cut()
    return answer or Answer()


def _exchange(
    asked: tuple[str, str, bytes | None, dict[str, str], str | None, bool],
    wait: float,
    secrets: tuple[str, ...],
    line: _Line,
    answers: list[Answer],
    max_answer: int,
    file: bool,
) -> None:
    # A write to a connection that was cut off raises SIGPIPE, which ends a process that
    # has restored its default. Blocked for this thread alone, it is an error like any other.
    if hasattr(signal, "pthread_sigmask"):
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGPIPE})
    deadline = time.monotonic() + wait
    try:
        url, method, body, headers, bearer, direct = asked
        request = Request(
            url,
            data=body,
            method=method,
            headers={**headers, "User-Agent": f"jay-sdk-python/{__version__}"},
        )
        if bearer is not None:
            request.add_unredirected_header("Authorization", f"Bearer {bearer}")
        # A proxy would read a plain http call, key included; this machine needs none.
        no_proxy = [ProxyHandler({})] if direct else []
        handlers = [handler() for handler in _HANDLERS]
        for handler in handlers:
            handler.line = line
        try:
            opener = build_opener(_NoRedirect, *handlers, *no_proxy)
            response: Any = opener.open(request, timeout=wait)
        except HTTPError as refused:
            response = refused
        with response:
            raw, ended = bytearray(), False
            while len(raw) <= max_answer and time.monotonic() < deadline:
                chunk = response.read1(_MAX_ANSWER)
                if not chunk:
                    ended = True
                    break
                raw += chunk
            # A body that ends short of what was announced is no answer.
            if getattr(response, "length", None) and len(raw) <= max_answer:
                late = time.monotonic() >= deadline
                answers.append(Answer() if late else Answer(why="IncompleteRead"))
                return
            # JSON that was cut does not parse; half a file would look whole
            whole = file and response.status == 200
            if whole and not ended and len(raw) <= max_answer:
                answers.append(Answer())
                return
            if response.headers.get("Content-Encoding") == "gzip":
                raw = _unzipped(raw, max_answer)
            request_id = _word(response.headers.get("X-Request-Id"), secrets)
            after = response.headers.get("Retry-After", "")
            answers.append(
                Answer(
                    response.status,
                    None
                    if len(raw) > max_answer
                    else {"file": UnshownBytes(raw)}
                    if whole
                    else _object(raw),
                    request_id,
                    date=response.headers.get("Date"),
                    retry_after=int(after) if re.fullmatch(r"\d{1,7}", after) else None,
                )
            )
    except Exception as failure:
        answers.append(Answer(why=_why(failure)))
    finally:
        line.close()


def _word(text: object, secrets: tuple[str, ...]) -> str | None:
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", text):
        return None
    return None if "jrp_" in text or any(s and s in text for s in secrets) else text


def _why(failure: Exception) -> str:
    """The class of what went wrong.

    Apart, so that no local of the caller's holds the exception: its traceback leads back to
    that frame, and the cycle would keep the socket open until the collector came.
    """
    reason = getattr(failure, "reason", None)  # urllib wraps what went wrong
    if not isinstance(reason, BaseException):
        reason = failure
    late = isinstance(reason, (TimeoutError, socket.timeout))  # two classes on 3.10
    return Answer.why if late else type(reason).__name__


def _unzipped(raw: bytearray, most: int) -> bytearray:
    """No more than `most` and one byte of it is made, whatever the bytes say."""
    import zlib

    return bytearray(zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(bytes(raw), most + 1))


def _object(raw: bytes | bytearray) -> dict[str, Any] | None:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None
