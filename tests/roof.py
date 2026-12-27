"""Jay's door for laptops and servers, held in memory: what `Stub` answers from."""

import base64
import json
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from issuer import EMAIL as EMAIL
from issuer import Issuer
from server import ROUTES, Call, Reply, Stub, check, refusal

from jay_sdk import _keys

AUDIENCE = "jay-sdk-test"


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def stamp(after: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=after)).isoformat(timespec="seconds")


def project(slug: str = "billing", state: str = "ok", **more: Any) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, slug)),
        "slug": slug,
        "name": slug.title(),
        "company": "Acme",
        "environment": "test",
        "state": state,
        "licence_last_day": "2027-01-31",
        "reading": "open",
        "areas": ["Sales", "Stock"],
        **more,
    }


def param(name: str, kind: str) -> dict[str, Any]:
    label = {"tr": name, "en": name}
    none = dict.fromkeys(("max_length", "choices", "choice_count"))
    return {"name": name, "type": kind, "label": label, **none}


def column(name: str, kind: str, type_: str | None = "string") -> dict[str, Any]:
    return {"name": name, "kind": kind, "label": name, "unit": None, "type": type_}


def query(key: str = "open_orders", system: str = "erp", **more: Any) -> dict[str, Any]:
    columns = [("number", "text", "string"), ("total", "money", "decimal"),
               ("due", "text", "date")]  # fmt: skip
    return {
        "key": key,
        "version": 1,
        "name": {"tr": "Bekleyenler", "en": "Open orders"},
        "description": "Orders not yet delivered",
        "area": "sales",
        "system": system,
        "params": [],
        "columns": [
            {"name": name, "kind": kind, "label": name, "unit": None, "type": type_}
            for name, kind, type_ in columns
        ],
        "types_known": True,
        "sample": False,
        **more,
    }


def page(rows: list[list[Any]] | None = None, **more: Any) -> dict[str, Any]:
    return {
        "query": {"key": "open_orders", "version": 1, "system": "erp"},
        "columns": [
            {"name": "number", "type": "string", "kind": "text"},
            {"name": "total", "type": "decimal", "kind": "money"},
            {"name": "due", "type": "date", "kind": "text"},
        ],
        "rows": [["A-1", "10.50", "2026-12-31"]] if rows is None else rows,
        "whole": True,
        "why_part": None,
        "next": None,
        "read_at": "2026-12-25T01:00:00+00:00",
        "sample": False,
        **more,
    }


class Roof:
    def __init__(self, stub: Stub, issuer: Issuer) -> None:
        self.stub, self.issuer = stub, issuer
        self.machines: dict[str, dict[str, Any]] = {}  # public key -> machine
        self.codes: dict[str, dict[str, Any]] = {}
        self.tokens: dict[str, dict[str, Any]] = {}
        self.issued: list[str] = []
        self.jtis: set[str] = set()
        self.projects = [project()]
        self.lose: set[str] = set()  # routes whose next answer is done and then lost
        self.instead: dict[str, list[Reply]] = {}  # route -> answers given in place of its own
        self.silent: set[str] = set()
        self.running: set[str] = set()  # ids of machines a copy of which holds the one place
        self.copies: dict[str, str] = {}  # token -> the copy it was asked for
        self.held: dict[str, set[str]] = {}  # id of a machine -> the copies that have a place
        self.left: list[str] = []  # the copies that said they ended
        self.listed: list[dict[str, Any]] = [query()]
        self.reading = "open"
        self.pages: list[dict[str, Any]] = [page()]  # one answer each, the last one stays
        self.waiting = False  # one more invitation of the person's waits for its owner
        self.ahead = 0.0  # how far Jay's clock is ahead of this machine's
        stub.reply = self.reply

    def reply(self, call: Call) -> Reply:
        route = call.kind
        name = route.rsplit("/", 1)[-1]
        if name in self.silent:
            return Reply(silent=True)
        if self.instead.get(name):
            return self.instead[name].pop(0)
        own = {"codes": "codes_", "try": "try_", "{id}": "run", "said": "say", "{file}": "file"}
        handler = getattr(self, own.get(name, name.replace("-", "_")))
        reply: Reply = handler(call)
        schema = ROUTES[route]["ok"]["body"]
        if (
            reply.status == ROUTES[route]["ok"]["status"]
            and schema
            and isinstance(reply.body, dict)
        ):
            self.stub.violations += check(schema, reply.body, f"the answer of {route}")
        if name in self.lose:
            self.lose.remove(name)
            return Reply(502, b"<html>bad gateway</html>")
        return reply

    def open_machines(self) -> list[dict[str, Any]]:
        return [m for m in self.machines.values() if not m["closed"]]

    def type_fingerprints(self) -> None:
        """What somebody does in Jay, without which no server gets a token, a `test` one too."""
        for machine in self.machines.values():
            machine["waiting"] = False

    def sign_in(self, call: Call) -> Reply:
        where = self.issuer.where
        return Reply(body=vars(where).copy())

    def _machine(self, key: str, name: str, kind: str, **more: Any) -> dict[str, Any]:
        machine = {"id": str(uuid.uuid4()), "key": key, "name": name, "kind": kind,
                   "closed": False, "waiting": False, "action": None, "ends_at": stamp(86400),
                   **more}  # fmt: skip
        self.machines[key] = machine
        return machine

    def laptops(self, call: Call) -> Reply:
        key, name = call.body["public_key"], call.body["name"]
        machine = self.machines.get(key)
        replaced = False
        if machine is None:
            for other in self.open_machines():
                if other["kind"] == "laptop" and other["name"] == name:
                    other["closed"] = replaced = True
            machine = self._machine(key, name, "laptop")
        elif machine["closed"]:
            return refusal(409, "key_known")
        return Reply(body={"machine_id": machine["id"], "audience": AUDIENCE,
                           "ends_at": machine["ends_at"], "replaced": replaced,
                           "waiting": self.waiting})  # fmt: skip

    def codes_(self, call: Call) -> Reply:
        code = f"mach_{len(self.codes):08x}_{secrets.token_urlsafe(16)[:22]}"
        self.codes[code] = {**call.body, "key": None}
        return Reply(body={"code": code, "expires_at": stamp(600)})

    def code(self, environment: str = "test", action: str = "serve") -> str:
        """A code made elsewhere, for a server to enrol with."""
        made = Call("", {}, b"", body={"environment": environment, "action": action})
        return str(self.codes_(made).body["code"])

    def enroll(self, call: Call) -> Reply:
        code = self.codes.get(call.body["code"])
        key = call.body["public_key"]
        if code is None or (code["key"] not in (None, key)):
            return refusal(401, "code_refused")
        if code["key"] is None:
            if key in self.machines:
                return refusal(401, "code_refused")
            code["key"] = key
            self._machine(key, call.body["name"], "server", action=code["action"],
                          environment=code["environment"], waiting=True)  # fmt: skip
        machine = self.machines[key]
        return Reply(body={"machine_id": machine["id"], "fingerprint": _keys.fingerprint(key),
                           "audience": AUDIENCE, "environment": machine["environment"],
                           "ends_at": machine["ends_at"]})  # fmt: skip

    def token(self, call: Call) -> Reply:
        head, claims, signature = call.body["assertion"].split(".")
        said = json.loads(unb64(claims))
        for machine in self.machines.values():
            if machine["id"] == said["iss"]:
                break
        else:
            return refusal(401, "unauthenticated")
        Ed25519PublicKey.from_public_bytes(unb64(machine["key"])).verify(
            unb64(signature), f"{head}.{claims}".encode()
        )
        if said["aud"] != AUDIENCE or said["jti"] in self.jtis:
            return refusal(401, "unauthenticated")
        self.jtis.add(said["jti"])
        now = time.time() + self.ahead
        if said["iat"] > now + 30 or said["exp"] < now - 30:
            times = {"jay_time": stamp(self.ahead), "machine_time": stamp()}
            return Reply(401, {"code": "clock_off", "message": "no", **times})
        if machine["closed"]:
            return refusal(403, "machine_closed")
        if machine["waiting"]:
            return refusal(403, "machine_waiting")
        copy = call.body.get("copy")
        if copy:
            held = self.held.setdefault(machine["id"], set())
            places = 4 if machine["kind"] == "laptop" else 1
            if machine["id"] in self.running or (copy not in held and len(held) >= places):
                return Reply(409, {"code": "another_copy", "message": "no"}, {"Retry-After": "40"})
            held.add(copy)
        token = f"jmt_{secrets.token_hex(6)}_{secrets.token_urlsafe(24)}"
        self.tokens[token] = machine
        self.issued.append(token)
        if copy:
            self.copies[token] = copy
        return Reply(body={"token": token, "expires_at": stamp(600)})

    def _holder(self, call: Call) -> str:
        return str(call.headers["authorization"].removeprefix("Bearer "))

    def leave(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        copy = self.copies[self._holder(call)]
        self.left.append(copy)
        self.held.get(self.tokens[self._holder(call)]["id"], set()).discard(copy)
        return Reply(204)

    def queries(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        return Reply(body={"reading": self.reading, "queries": self.listed})

    def read(self, call: Call) -> Reply:
        if self._holder(call) not in self.tokens:
            return refusal(401, "unauthenticated")
        return Reply(body=self.pages.pop(0) if len(self.pages) > 1 else self.pages[0])

    def me(self, call: Call) -> Reply:
        machine = self.tokens.get(call.headers["authorization"].removeprefix("Bearer "))
        if machine is None:
            return refusal(401, "unauthenticated")
        person = {"email": EMAIL} if machine["kind"] == "laptop" else None
        shown = {name: machine[name] for name in ("id", "name", "kind", "action", "ends_at")}
        return Reply(body={"machine": shown, "person": person, "projects": self.projects})
