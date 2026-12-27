"""A pairing that works stays until the next one does."""

import socket
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cli import key_files, signs_in, state_base, types
from issuer import browser
from roof import Roof
from server import Call, Reply, refusal

from jay_sdk import _access, _keys, _login, _machine
from jay_sdk._cli import main


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "box")


def read(roof: Roof) -> _keys.Pairing:
    pairing = _keys.read(state_base(), roof.stub.url, "box")
    assert pairing is not None
    _keys.assertion(pairing, 0)  # it still signs
    return pairing


def every_file(tmp_path: Path) -> list[Path]:
    return [path for path in (tmp_path / "state").rglob("*") if path.is_file()]


def ctrl_c(*_: Any, **__: Any) -> Any:
    raise KeyboardInterrupt


class Pairs:
    """The command under test, with a finished pairing already made by it."""

    def __init__(self, roof: Roof, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
        self.roof, self.monkeypatch, self.command = roof, monkeypatch, command
        self.route = "laptops" if command == "login" else "enroll"
        self.module: Any = _login if command == "login" else _machine
        self.code = ""
        if command == "login":
            signs_in(monkeypatch, roof.issuer)
        assert self.run(new=True) == 0

    def run(self, new: bool = False) -> int:
        if self.command == "login":
            return main(["login"])
        if new:
            self.code = self.roof.code()
        types(self.monkeypatch, self.code)
        return main(["machine", "enroll"])


def no_answer(pairs: Pairs) -> int:
    pairs.roof.silent.add(pairs.route)
    pairs.monkeypatch.setattr("jay_sdk._access.WAIT", 1.0)
    try:
        return pairs.run(new=True)
    finally:
        pairs.roof.silent.clear()
        pairs.monkeypatch.setattr("jay_sdk._access.WAIT", 20.0)


def server_error(pairs: Pairs) -> int:
    pairs.roof.lose.add(pairs.route)
    return pairs.run(new=True)


def interrupted(pairs: Pairs) -> int:
    real: Callable[..., Any] = pairs.module.fetch

    def fetch(where: Any, method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        if path.endswith(pairs.route):
            ctrl_c()
        return real(where, method, path, *args, **kwargs)

    with pairs.monkeypatch.context() as patch:
        patch.setattr(pairs.module, "fetch", fetch)
        return pairs.run(new=True)


@pytest.mark.parametrize("command", ["login", "enroll"])
@pytest.mark.parametrize(("fails", "ends"), [(no_answer, 1), (server_error, 1), (interrupted, 130)])
def test_a_call_that_comes_to_nothing_leaves_the_pairing(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: str,
    fails: Callable[[Pairs], int],
    ends: int,
) -> None:
    pairs = Pairs(roof, monkeypatch, command)
    former = read(roof)
    assert fails(pairs) == ends
    assert read(roof) == former
    assert pairs.run() == 0  # the same key, and the same code, again
    assert read(roof).private != former.private
    assert every_file(tmp_path) == key_files(tmp_path) and len(key_files(tmp_path)) == 1


def test_the_waiting_key_is_the_one_sent_again(roof: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    pairs = Pairs(roof, monkeypatch, "enroll")
    assert server_error(pairs) == 1
    assert pairs.run() == 0
    one, two = [c.body["public_key"] for c in roof.stub.calls if c.kind.endswith("enroll")][1:]
    assert one == two


def test_a_fingerprint_that_differs_leaves_the_former_pairing(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pairs = Pairs(roof, monkeypatch, "enroll")
    former = read(roof)
    answer = roof.enroll

    def enroll(call: Call) -> Reply:
        reply = answer(call)
        reply.body["fingerprint"] = "AAAAA-BBBBB-CCCCC-DDDDD"
        return reply

    with monkeypatch.context() as patch:
        patch.setattr(roof, "enroll", enroll)
        assert pairs.run(new=True) == 1
    assert read(roof) == former and every_file(tmp_path) == key_files(tmp_path)
    assert pairs.run(new=True) == 0 and len(every_file(tmp_path)) == 1


@pytest.mark.parametrize("command", ["login", "enroll"])
@pytest.mark.parametrize("step", ["before the new one is in place", "before the old key goes"])
def test_a_kill_between_two_steps_leaves_a_pairing_that_works(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str, step: str
) -> None:
    pairs = Pairs(roof, monkeypatch, command)
    former = read(roof)
    write = _keys.write

    def killed(base: Path, pairing: _keys.Pairing, **options: Any) -> None:
        if pairing.machine_id:
            ctrl_c()
        write(base, pairing, **options)

    with monkeypatch.context() as patch:
        if step == "before the old key goes":
            patch.setattr(_keys, "discard", ctrl_c)
        else:
            patch.setattr(_keys, "write", killed)
        assert pairs.run(new=True) == 130
    now = read(roof)
    assert (now == former) == (step == "before the new one is in place")
    assert pairs.run(new=step == "before the old key goes") == 0
    assert read(roof).private not in (former.private, now.private if now != former else b"")
    assert every_file(tmp_path) == key_files(tmp_path) and len(key_files(tmp_path)) == 1


def paired_meanwhile(pairs_as: str, roof: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second run, from start to end, while the first one waits for its person."""
    if pairs_as == "login":
        signs_in(monkeypatch, roof.issuer)
        assert main(["login"]) == 0
    else:
        types(monkeypatch, roof.code())
        assert main(["machine", "enroll"]) == 0


def first_of_two(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    second: str,
    then: Callable[[], None],
) -> int:
    """`first` waits for its person; meanwhile `second` pairs, and `then` befalls Jay."""
    meanwhile: list[bytes] = []

    def waits() -> None:
        with monkeypatch.context() as patch:
            paired_meanwhile(second, roof, patch)
        meanwhile.append(key_files(state_base().parent)[0].read_bytes())
        then()

    if first == "login":
        signs_in(monkeypatch, roof.issuer)  # the person says yes to their own account
        opens = browser(roof.issuer)

        def opened(address: str) -> bool:
            waits()
            return opens(address)

        monkeypatch.setattr(webbrowser, "open", opened)
        ended = main(["login"])
    else:
        code = roof.code()

        def asked(prompt: str) -> str:
            waits()
            return code

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("getpass.getpass", asked)
        ended = main(["machine", "enroll"])
    [path] = key_files(state_base().parent)  # a key may wait beside it
    assert path.read_bytes() == meanwhile[0]  # the second's pairing, as it left it
    read(roof)
    return ended


@pytest.mark.parametrize("command", ["login", "enroll"])
@pytest.mark.parametrize("fails", ["no answer", "a 5xx", "a refusal", "Ctrl-C"])
def test_a_pairing_made_while_another_run_waits_is_left_to_work(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, command: str, fails: str
) -> None:
    route = "laptops" if command == "login" else "enroll"

    def then() -> None:
        if fails == "no answer":
            roof.silent.add(route)
            monkeypatch.setattr("jay_sdk._access.WAIT", 1.0)
        elif fails == "a 5xx":
            roof.lose.add(route)
        elif fails == "a refusal":
            roof.instead[route] = [refusal(403, "invitation_waiting")]
        else:
            monkeypatch.setattr(_login if command == "login" else _machine, "fetch", ctrl_c_at)

    real = _access.fetch

    def ctrl_c_at(where: Any, method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        if path.endswith(route):
            ctrl_c()
        return real(where, method, path, *args, **kwargs)

    ended = first_of_two(roof, monkeypatch, command, command, then)
    assert ended == (130 if fails == "Ctrl-C" else 1)


@pytest.mark.parametrize(("first", "second"), [("login", "enroll"), ("enroll", "login")])
def test_a_pairing_of_the_other_kind_made_meanwhile_is_not_written_over(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    first: str,
    second: str,
) -> None:
    assert first_of_two(roof, monkeypatch, first, second, roof.stub.calls.clear) == 2
    assert "--name" in capsys.readouterr().err
    sent = [c.kind for c in roof.stub.calls if c.kind.endswith(("laptops", "enroll"))]
    assert sent == []
