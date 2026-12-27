"""A machine already paired with the stub: its key file, and Jay's side of it."""

from typing import Any

from roof import AUDIENCE, Roof

from jay_sdk import _disk, _keys


def pair(roof: Roof, name: str = "dev-box", kind: str = "laptop", **more: Any) -> dict[str, Any]:
    made = _keys.new(name, kind, roof.stub.url)
    machine = roof._machine(_keys.public(made), name, kind, **more)
    made.machine_id, made.audience = machine["id"], AUDIENCE
    _keys.write(_disk.root(None), made)
    return machine
