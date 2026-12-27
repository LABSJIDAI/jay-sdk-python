"""A stand-in sign-in server, and what a browser and a local program do to the listener."""

import base64
import hashlib
import json
import socket
import threading
from collections.abc import Callable
from contextlib import suppress
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from jay_sdk._sign_in import SignIn

SCOPE = "openid profile urn:example:project:123:aud"
EMAIL = "dev@example.com"
_CLAIMS = base64.urlsafe_b64encode(json.dumps({"email": EMAIL}).encode()).rstrip(b"=").decode()
ACCESS, ID, REFRESH = "access-AAAA.bbbb", f"id-CCCC.{_CLAIMS}.dddd", "refresh-EEEE"


class Issuer:
    """A stand-in sign-in server: its codes work once, and only with their verifier."""

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}  # code -> the challenge it was asked with
        self.asked: list[dict[str, str]] = []  # what each authorize address held
        self.forms: list[dict[str, str]] = []
        self.headers: list[dict[str, str]] = []
        self.answer: tuple[int, Any] | None = None  # in place of the tokens
        self.on_token: Callable[[], None] = lambda: None
        issuer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
                issuer.headers.append({k.lower(): v for k, v in self.headers.items()})
                form = dict(parse_qsl(raw))
                issuer.forms.append(form)
                issuer.on_token()
                status, body = issuer.answer or issuer.exchange(form)
                sent = body if isinstance(body, bytes) else json.dumps(body).encode()
                with suppress(ConnectionError):  # a command ended by Ctrl-C has gone
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(sent)))
                    if status == 302:
                        self.send_header("Location", "/elsewhere")
                    self.end_headers()
                    self.wfile.write(sent)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.where = SignIn(f"{url}/authorize", f"{url}/token", "cli-1", SCOPE)
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()

    def authorize(self, address: str) -> tuple[str, str, str]:
        """What the server does with the browser: (where to come back, state, a code)."""
        self.asked.append(dict(parse_qsl(urlsplit(address).query)))
        asked = self.asked[-1]
        code = f"code-{len(self.asked)}-SECRET"
        self.codes[code] = asked["code_challenge"]
        return asked["redirect_uri"], asked["state"], code

    def exchange(self, form: dict[str, str]) -> tuple[int, Any]:
        challenge = self.codes.pop(form.get("code", ""), None)
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        if (
            challenge != base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            or form.get("grant_type") != "authorization_code"
            or form.get("client_id") != "cli-1"
            or form.get("redirect_uri") != self.asked[-1]["redirect_uri"]
        ):
            return 400, {"error": "invalid_grant", "error_description": "SERVER-WORDS"}
        return 200, {"access_token": ACCESS, "id_token": ID, "refresh_token": REFRESH}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def ask(address: str, query: str = "", method: str = "GET") -> tuple[int, dict[str, str], bytes]:
    """One request of a local program to the listener."""
    parts = urlsplit(address)
    assert parts.hostname is not None
    line = HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        line.request(method, parts.path + (f"?{query}" if query else ""))
        reply = line.getresponse()
        return reply.status, dict(reply.getheaders()), reply.read()
    finally:
        line.close()


def back(to: str, state: str, code: str) -> tuple[int, dict[str, str], bytes]:
    return ask(to, urlencode({"state": state, "code": code}))


def closed(address: str) -> bool:
    port = urlsplit(address).port
    assert port is not None
    try:
        socket.create_connection(("127.0.0.1", port), timeout=10).close()
    except ConnectionRefusedError:
        return True
    return False


def browser(
    issuer: Issuer, play: Callable[[str, str, str], object] = back
) -> Callable[[str], bool]:
    def open_browser(address: str) -> bool:
        play(*issuer.authorize(address))
        return True

    return open_browser
