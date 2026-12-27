"""A local stand-in for Jay that checks every request against the contract."""

import json
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "contract" / "sdk-v1.json").read_text(encoding="utf-8")
)
ACCESS_CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "contract" / "access.json").read_text(encoding="utf-8")
)
CALLS_CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "contract" / "calls.json").read_text(encoding="utf-8")
)
QUERY_CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "contract" / "query.json").read_text(encoding="utf-8")
)
AGENT_RUNS_CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "contract" / "agent_runs.json").read_text(encoding="utf-8")
)
RUNS_CONTRACT: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "contract" / "runs.json").read_text(encoding="utf-8")
)
ROUTES: dict[str, Any] = {
    **RUNS_CONTRACT["routes"],
    **ACCESS_CONTRACT["routes"],
    **QUERY_CONTRACT["routes"],
    **CALLS_CONTRACT["routes"],
    **AGENT_RUNS_CONTRACT["routes"],
}
READ = "POST /sdk/v1/queries/{key}/read"
KEY = "jrp_test_0123456789abcdefSECRET"
_KNOWN = {"type", "anyOf", "pattern", "required", "properties", "maximum", "minimum", "format",
          "items", "enum", "maxLength", "additionalProperties"}  # fmt: skip
_PROSE = {"description", "title"}
_TYPES: dict[str, Any] = {"string": str, "integer": int, "number": (int, float), "object": dict,
                          "null": type(None), "array": list, "boolean": bool}  # fmt: skip


def check(schema: dict[str, Any], value: Any, where: str) -> list[str]:
    """What of `value` the schema does not allow. A keyword it cannot check is an error."""
    if unknown := schema.keys() - _KNOWN - _PROSE:
        raise NotImplementedError(f"the stub cannot check {unknown} at {where}")
    if not schema:  # anything: a result, a row's cell
        return []
    if "anyOf" in schema:
        results = [check(option, value, where) for option in schema["anyOf"]]
        return [] if [] in results else [f"{where}: fits none of anyOf"]
    kind = schema["type"]
    if not isinstance(value, _TYPES[kind]) or isinstance(value, bool) != (kind == "boolean"):
        return [f"{where}: not a {schema['type']}"]
    errors: list[str] = []
    if "maxLength" in schema and isinstance(value, str) and len(value) > schema["maxLength"]:
        errors.append(f"{where}: too long")
    if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
        errors.append(f"{where}: does not match the pattern")
    if "maximum" in schema and isinstance(value, (int, float)) and value > schema["maximum"]:
        errors.append(f"{where}: over the maximum")
    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        errors.append(f"{where}: under the minimum")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: not one of {schema['enum']}")
    if "items" in schema:
        for at, item in enumerate(value):
            errors += check(schema["items"], item, f"{where}[{at}]")
    if (form := schema.get("format")) == "date-time":
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None or not 2000 <= moment.year <= 9998:
            errors.append(f"{where}: no offset, or a year out of range")
    elif form == "date":
        date.fromisoformat(value)
    elif form == "uuid":
        uuid.UUID(value)
    elif form == "decimal":
        Decimal(value)
    elif form is not None:
        raise NotImplementedError(f"the stub cannot check the format {form} at {where}")
    if isinstance(more := schema.get("additionalProperties"), dict):
        for name, item in value.items():
            errors += check(more, item, f"{where}.{name}")
    elif schema["type"] == "object" and "properties" in schema:  # else: any names
        properties = schema["properties"]
        errors += [f"{where}: {name} is missing" for name in schema.get("required", [])
                   if name not in value]  # fmt: skip
        for name, item in value.items():
            # Jay ignores a field it does not know; here that would hide a misspelled one.
            if name in properties:
                errors += check(properties[name], item, f"{where}.{name}")
            else:
                errors.append(f"{where}: {name} is not in the contract")
    return errors


@dataclass
class Call:
    path: str
    headers: dict[str, str]
    raw: bytes
    kind: str = ""  # "start", "end", or an access route as "POST /sdk/v1/token"
    program: str = ""
    run_id: str = ""
    body: dict[str, Any] = field(default_factory=dict)
    parts: dict[str, str] = field(default_factory=dict)  # what the path's {names} held
    query: dict[str, str] = field(default_factory=dict)


@dataclass
class Reply:
    status: int = 200
    body: Any = None  # a dict is sent as JSON, bytes as they are
    headers: dict[str, str] = field(default_factory=dict)
    silent: bool = False  # never answer
    drip: bool = False  # one byte at a time
    more: int = 0  # bytes announced and never sent
    short: bool = False  # and the line closed, not left open


def refusal(status: int, code: str, request_id: str = "req-1") -> Reply:
    return Reply(status, {"code": code, "message": "no"}, {"X-Request-Id": request_id})


def good(call: Call) -> Reply:
    if call.kind == "start":
        return Reply(body={"run_id": call.run_id, "stopped": False})
    return Reply(body={"run_id": call.run_id, "outcome": call.body.get("outcome")})


def _inspect_access(call: Call) -> list[str]:
    """A laptop's or a server's call against `contract/access.json`."""
    route = ROUTES[call.kind]
    errors: list[str] = []
    for contract in (CALLS_CONTRACT, AGENT_RUNS_CONTRACT):
        limits = contract["limits"]["body_bytes"]
        most = limits.get(call.kind, limits["else"])
        if call.kind in contract["routes"] and len(call.raw) > most:
            errors.append(f"{call.kind}: the body is too large")
    for name, schema in route.get("query", {}).items():
        if isinstance(schema, dict):  # runs.json says its query in prose
            errors += check(schema, call.query.get(name), f"{call.kind}.{name}")
    if unknown := call.query.keys() - route.get("query", {}).keys():
        errors.append(f"{call.kind}: {unknown} is not in the contract")
    for name, schema in route.get("headers", {}).items():
        errors += check(schema, call.headers.get(name.lower()), f"{call.kind}.{name}")
    bearer = call.headers.get("authorization", "")
    wanted = {None: r"", "sign-in": r"Bearer (?!jmt_)\S+", "token": r"Bearer jmt_\S+"}
    if not re.fullmatch(wanted[route["auth"]], bearer):
        errors.append(f"{call.kind}: the wrong Authorization")
    if route["body"] is None:
        return errors + ([f"{call.kind}: a body"] if call.raw else [])
    if call.headers.get("content-type") != "application/json":
        errors.append(f"{call.kind}: the body is not declared as JSON")
    call.body = json.loads(call.raw)
    return errors + check(route["body"], call.body, call.kind)


def _inspect(call: Call) -> list[str]:
    for template in CONTRACT["paths"]:
        pattern = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]*)", template)
        if match := re.fullmatch(pattern, call.path):
            break
    else:
        return [f"no such path: {call.path}"]
    operation = CONTRACT["paths"][template]["post"]
    call.kind = "end" if "run_id" in match.groupdict() else "start"
    errors: list[str] = []
    for parameter in operation["parameters"]:
        errors += check(parameter["schema"], match[parameter["name"]], parameter["name"])
    if not re.fullmatch(r"Bearer jrp_\S+", call.headers.get("authorization", "")):
        errors.append("no report key in Authorization")
    # PowerShell's and C#'s own classes name the charset too
    declared = call.headers.get("content-type", "").lower().replace(" ", "")
    if declared not in ("application/json", "application/json;charset=utf-8"):
        errors.append("the body is not declared as JSON")
    if len(call.raw) > CONTRACT["x-limits"]["body_bytes"]:
        errors.append("the body is too large")
    call.body = json.loads(call.raw)
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    errors += check(schema, call.body, call.kind)
    note = (call.body.get("told") or {}).get("note")
    if note is not None and len(note) > 200:
        errors.append("the note is over 200 characters")
    call.program = match["program"]
    call.run_id = match.groupdict().get("run_id") or call.body.get("run_id", "")
    return errors


def _route(call: Call, asked: str) -> bool:
    """Whether a route of a contract was asked for; if so, `kind` names it."""
    path, _, query = asked.partition("?")
    for route in ROUTES:
        pattern = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", route)
        if match := re.fullmatch(pattern, path):
            call.kind, call.parts = route, match.groupdict()
            call.query = dict(parse_qsl(query))
            return True
    return False


class Stub:
    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.violations: list[str] = []
        self.reply: Callable[[Call], Reply] = good
        self._closed = threading.Event()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self._take()

            def do_GET(self) -> None:
                self._take()

            def do_PUT(self) -> None:
                self._take()

            def do_DELETE(self) -> None:
                self._take()

            def _take(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                headers = {name.lower(): value for name, value in self.headers.items()}
                call = Call(self.path, headers, self.rfile.read(length))
                route = f"{self.command} {self.path}"
                if _route(call, route):
                    stub.violations += _inspect_access(call)
                elif self.command == "POST":
                    stub.violations += _inspect(call)
                else:
                    stub.violations.append(route)
                    self.send_error(405)
                    return
                stub.calls.append(call)
                stub._send(self, stub.reply(call))

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()

    def _send(self, handler: BaseHTTPRequestHandler, reply: Reply) -> None:
        if reply.silent:
            self._closed.wait(30)
            return
        body = reply.body if isinstance(reply.body, bytes) else json.dumps(reply.body).encode()
        if reply.status == 204:
            body = b""
        try:
            if "Date" in reply.headers:
                handler.send_response_only(reply.status)  # or a second Date stands first
            else:
                handler.send_response(reply.status)
            for name, value in reply.headers.items():
                handler.send_header(name, value)
            handler.send_header("Content-Length", str(len(body) + reply.more))
            handler.end_headers()
            if not reply.drip:
                handler.wfile.write(body)
                if reply.more and not reply.short:
                    self._closed.wait(30)
                return
            for byte in body:
                if self._closed.wait(0.1):
                    return
                handler.wfile.write(bytes([byte]))
        except OSError:
            pass  # the client gave up, as some tests want

    def close(self) -> None:
        self._closed.set()
        self._server.shutdown()
        self._server.server_close()

    def of(self, kind: str) -> list[Call]:
        return [call for call in self.calls if call.kind == kind]
