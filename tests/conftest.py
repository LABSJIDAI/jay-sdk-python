from collections.abc import Iterator
from pathlib import Path

import pytest
from issuer import Issuer
from paired import pair
from roof import Roof
from server import Stub
from serving import Serving, server_pairing
from tasks import Tasking

from jay_sdk import _ask, _client, _query, _serve, _session


@pytest.fixture
def stub() -> Iterator[Stub]:
    server = Stub()
    yield server
    server.close()
    assert server.violations == []


@pytest.fixture
def issuer() -> Iterator[Issuer]:
    server = Issuer()
    yield server
    server.close()


@pytest.fixture
def roof(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Roof:
    """The stub as Jay's door, with `JAY_BASE_URL` pointing at it."""
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    return Roof(stub, issuer)


@pytest.fixture
def jay_side(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Serving:
    """Jay's side of a served tool, with a server paired to it."""
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    monkeypatch.setattr(_serve, "KEEP_EVERY", 0.05)
    roof = Serving(stub, issuer)
    server_pairing(roof)
    return roof


@pytest.fixture(autouse=True)
def _no_settings_from_the_machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (
        "JAY_REPORT_KEY",
        "JAY_MACHINE",
        "JAY_PROJECT",
        "JAY_COPY",
        "JAY_DEV_PID",
        "JAY_DEV_AT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_client, "DEFAULT_URL", "https://jay.invalid")  # never the real Jay
    # a closed door, which child processes inherit: a test that means the public address says so
    monkeypatch.setenv("JAY_BASE_URL", "http://127.0.0.1:9")
    # never the folder of whoever runs the tests; child processes inherit it
    monkeypatch.setenv("JAY_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def laptop(roof: Roof) -> Roof:
    pair(roof)
    return roof


@pytest.fixture(autouse=True)
def _a_new_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """No token held, no sample said, and no long pause between tries."""
    monkeypatch.setattr(_session, "_SESSIONS", {})
    monkeypatch.setattr(_session, "_COPIES", {})
    monkeypatch.setattr(_query, "_said_sample", False)
    monkeypatch.setattr(_query, "FIRST_PAUSE", 0.01)


@pytest.fixture
def door(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Tasking:
    """A server paired for `run`: it begins tasks and serves nothing."""
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    monkeypatch.setattr(_ask, "PACE", 0.01)
    monkeypatch.setattr(_query, "FIRST_PAUSE", 0.01)
    door = Tasking(stub, issuer)
    pair(door, "box", "server", action="run", environment="test")
    return door


@pytest.fixture
def laptop_door(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Tasking:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    monkeypatch.setattr(_ask, "PACE", 0.01)
    door = Tasking(stub, issuer)
    pair(door)
    return door
