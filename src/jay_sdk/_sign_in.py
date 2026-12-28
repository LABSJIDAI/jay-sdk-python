"""Signing in: an authorization code with PKCE, brought back to this machine by the browser.

The two tokens are handed to the caller and kept nowhere.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import socketserver
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode

from ._client import Answer, _address, call
from ._keys import b64url

_Code = Literal["no_browser", "no_listener", "timeout", "refused", "bad_answer", "bad_address"]
_TOKEN = re.compile(r"[!-~]{1,8192}")
_WORD = re.compile(r"[a-z_]{1,64}")
_EXCHANGE = 30.0  # seconds the token request gets, apart from the person's own time
_PAGE = b"<!doctype html><meta charset=utf-8><title>Jay</title><p>You can close this window.</p>"


@dataclass(frozen=True)
class SignIn:
    """Where to sign in, as Jay says it."""

    authorize: str
    token: str
    client_id: str
    scope: str


@dataclass(frozen=True)
class Tokens:
    access: str = field(repr=False)
    id: str = field(repr=False)


class SignInError(Exception):
    def __init__(self, code: _Code, detail: str | None = None) -> None:
        super().__init__(f"{code} ({detail})" if detail else code)
        self.code = code
        self.detail = detail


def sign_in(
    where: SignIn,
    *,
    wait: float = 300.0,
    open_browser: Callable[[str], bool] = webbrowser.open,
) -> Tokens:
    """Open the browser at the sign-in server and wait `wait` seconds for it to come back."""
    local = _checked(where)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    deadline = time.monotonic() + wait
    try:
        listener = _Listener(state)
    except OSError as failure:
        raise SignInError("no_listener", type(failure).__name__) from None
    # served from a thread of its own: a browser in the terminal returns only when it is closed
    threading.Thread(target=listener.serve_forever, args=(0.05,), daemon=True).start()
    try:
        redirect = f"http://127.0.0.1:{listener.server_address[1]}/callback"
        query = {
            "response_type": "code",
            "client_id": where.client_id,
            "redirect_uri": redirect,
            "scope": where.scope,
            "state": state,
            "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
            "prompt": "login",
        }
        try:
            opened = open_browser(f"{where.authorize}?{urlencode(query)}")
        except webbrowser.Error:
            opened = False
        if not opened:
            raise SignInError("no_browser")
        # Short sleeps, so that Ctrl-C is heard on every system; not `done.wait`, in whose lock a
        # Ctrl-C at the wrong instant ends as a RuntimeError.
        while not listener.done.is_set():
            if time.monotonic() >= deadline:
                raise SignInError("timeout")
            time.sleep(0.1)
    finally:
        listener.shutdown()
        listener.server_close()
    came = listener.answer
    if "error" in came:
        word = came["error"]
        raise SignInError("refused", word if _WORD.fullmatch(word) else None)
    form = {
        "grant_type": "authorization_code",
        "code": came["code"],
        "redirect_uri": redirect,
        "client_id": where.client_id,
        "code_verifier": verifier,
    }
    answer = call(
        where.token,
        method="POST",
        body=urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        bearer=None,
        direct=local,
        wait=_EXCHANGE,
        secrets=(came["code"], verifier),
    )
    return _tokens(answer)


def _checked(where: SignIn) -> bool:
    """Whether the token request stays on this machine; raises for an address not to be used."""
    try:
        _address(where.authorize)
        _, local = _address(where.token)
    except ValueError:
        raise SignInError("bad_address") from None
    # a refresh token would outlive the command that asked for it
    if "offline_access" in where.scope:
        raise SignInError("bad_address", "offline_access")
    return local


def _tokens(answer: Answer) -> Tokens:
    body = answer.body or {}
    if answer.status == 0:
        raise SignInError("timeout", answer.why)
    if 400 <= answer.status < 500:
        word = body.get("error")
        plain = isinstance(word, str) and _WORD.fullmatch(word) is not None
        raise SignInError("refused", word if plain else None)
    access, identity = body.get("access_token"), body.get("id_token")
    if (
        answer.status == 200
        and isinstance(access, str)
        and isinstance(identity, str)
        and _TOKEN.fullmatch(access)
        and _TOKEN.fullmatch(identity)
    ):
        return Tokens(access, identity)
    raise SignInError("bad_answer")


class _Listener(ThreadingHTTPServer):
    """On this machine alone, for one right answer. A thread for each connection, so that
    one that says nothing holds nobody up.
    """

    allow_reuse_address = False  # on Windows it would let another program take the port

    def __init__(self, state: str) -> None:
        self.state = state.encode()
        self.answer: dict[str, str] = {}
        self.done = threading.Event()
        self.first = threading.Lock()  # taken by the first right answer and never given back
        super().__init__(("127.0.0.1", 0), _Callback)

    def server_bind(self) -> None:
        # HTTPServer's own also looks its name up, which hangs on some machines
        socketserver.TCPServer.server_bind(self)

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a local program that breaks off is not the person's business


class _Callback(BaseHTTPRequestHandler):
    server: _Listener
    timeout = 60

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        try:
            pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=20)
        except ValueError:
            pairs = []
        said = dict(pairs)
        if not (
            path == "/callback"
            and len(said) == len(pairs)  # no parameter twice
            and hmac.compare_digest(said.get("state", "").encode(), self.server.state)
            and ("code" in said or "error" in said)
            and self.server.first.acquire(blocking=False)
        ):
            self._reply(404)
            return
        self.server.answer = said
        try:
            self._reply(200, _PAGE)
        finally:
            self.server.done.set()

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._reply(404)  # the stdlib's own page repeats what was sent

    def __getattr__(self, name: str) -> Any:
        if name.startswith("do_"):  # any other method is not the answer either
            return lambda: self._reply(404)
        raise AttributeError(name)

    def _reply(self, status: int, page: bytes = b"") -> None:
        if self.request_version == "HTTP/0.9":  # or no status line and no header is sent
            self.request_version = "HTTP/1.0"
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, format: str, *args: Any) -> None:
        pass  # the request line holds the code
