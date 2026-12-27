"""`jay login`: a sign-in, a key of this laptop's own, and nothing of the sign-in kept."""

import io
import socket
import stat
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest
from cli import key_files, pairings, saved, signs_in
from issuer import ACCESS, ID, REFRESH, ask, back, closed
from roof import EMAIL, Roof, project
from server import Reply, refusal

from jay_sdk import _access
from jay_sdk._cli import main


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "dev-box")


def test_login_pairs_this_laptop_and_says_who_signed_in(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    roof.projects = [project("billing"), project("stock", "licence_ended")]
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    out = capsys.readouterr().out
    for word in (EMAIL, "dev-box", "Acme", "billing", "stock", _access.SAY["licence_ended"]):
        assert word in out
    assert "replaced" not in out.lower()
    assert "`test` does not mean made-up rows" in out
    pairing = saved(tmp_path)
    [machine] = roof.open_machines()
    assert (pairing["name"], pairing["kind"], pairing["machine_id"]) == (
        "dev-box",
        "laptop",
        machine["id"],
    )
    assert pairings(roof.stub.url) == ["dev-box"]
    assert [call.kind.rsplit("/")[-1] for call in roof.stub.calls] == [
        "sign-in",
        "laptops",
        "token",
        "me",
    ]
    [proof] = [c.body for c in roof.stub.calls if "assertion" in c.body]
    assert "copy" not in proof


def test_login_asks_for_a_fresh_sign_in(roof: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    assert roof.issuer.asked[0]["prompt"] == "login"


def test_login_listens_on_loopback_alone_and_closes_after_one_answer(
    roof: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    redirect = roof.issuer.asked[0]["redirect_uri"]
    assert urlsplit(redirect).hostname == "127.0.0.1" and closed(redirect)


def test_a_foreign_state_is_refused_and_the_wait_goes_on(
    roof: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []

    def play(to: str, state: str, code: str) -> None:
        seen.append(ask(to, urlencode({"state": "x" * 43, "code": "other"}))[0])
        back(to, state, code)

    signs_in(monkeypatch, roof.issuer, play)
    assert main(["login"]) == 0 and seen == [404]


def test_no_browser_says_what_to_do_and_ends_in_seconds(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(webbrowser, "open", lambda address: False)
    before = time.monotonic()
    assert main(["login"]) == 1
    assert time.monotonic() - before < 5
    err = capsys.readouterr().err
    told, rest = err.split("\n", 1)
    assert told.startswith("jay: Jay's address is ")
    assert "jay machine enroll" in rest and "http" not in rest  # no address to carry elsewhere
    assert key_files(tmp_path) == []


def test_the_sign_ins_tokens_are_never_written_down(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    said = "".join(capfd.readouterr())
    kept = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    for secret in (ACCESS, ID, REFRESH, *roof.issued, saved(tmp_path)["private"]):
        assert secret not in said
    for secret in (ACCESS, ID, REFRESH, *roof.issued):
        assert secret.encode() not in kept
    if sys.platform != "win32":
        assert stat.S_IMODE(key_files(tmp_path)[0].stat().st_mode) == 0o600


def test_signing_in_again_replaces_the_former_pairing_and_says_so(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login", "--name", "work"]) == 0
    first = saved(tmp_path)["private"]
    capsys.readouterr()
    assert main(["login", "--name", "work"]) == 0
    assert "Replaced the pairing named work" in capsys.readouterr().out
    assert saved(tmp_path)["private"] != first and len(roof.open_machines()) == 1


@pytest.mark.parametrize("before", [0, 1])
def test_an_answer_lost_after_laptops_ends_with_one_pairing(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: int
) -> None:
    signs_in(monkeypatch, roof.issuer)
    for _ in range(before):
        assert main(["login"]) == 0
    roof.lose.add("laptops")
    assert main(["login"]) == 1
    assert main(["login"]) == 0
    one, two = [c.body["public_key"] for c in roof.stub.calls if c.kind.endswith("laptops")][-2:]
    assert one == two  # the same key, so the same machine
    [machine] = roof.open_machines()
    assert saved(tmp_path)["machine_id"] == machine["id"]


def test_a_refusal_leaves_the_former_pairing_as_it_was(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    former = saved(tmp_path)
    roof.instead["laptops"] = [refusal(404, "no_project")]
    assert main(["login"]) == 1
    assert saved(tmp_path) == former
    assert "somebody of your company adds you to a project" in capsys.readouterr().err


@pytest.mark.parametrize(("times", "ends"), [(1, 0), (2, 1)])
def test_a_known_key_is_answered_with_one_new_key_and_no_loop(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, times: int, ends: int
) -> None:
    signs_in(monkeypatch, roof.issuer)
    roof.instead["laptops"] = [refusal(409, "key_known") for _ in range(times)]
    assert main(["login"]) == ends
    keys = [c.body["public_key"] for c in roof.stub.calls if c.kind.endswith("laptops")]
    assert len(keys) == 2 and keys[0] != keys[1]


def test_a_server_pairing_is_not_written_over(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    monkeypatch.setattr("getpass.getpass", lambda prompt: roof.code())
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert main(["machine", "enroll"]) == 0
    before = saved(tmp_path)
    assert main(["login"]) == 2
    assert "--name" in capsys.readouterr().err and saved(tmp_path) == before


def test_a_sign_in_server_that_does_not_answer_is_named_by_the_errors_class(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    roof.issuer.on_token = lambda: None
    where = vars(roof.issuer.where) | {"token": "http://127.0.0.1:9/token"}
    roof.instead["sign-in"] = [Reply(200, where)]
    assert main(["login"]) == 1
    assert "ConnectionRefusedError" in capsys.readouterr().err


@pytest.mark.parametrize("route", ["token", "me"])
def test_a_laptop_that_is_paired_is_said_to_be_when_only_the_look_fails(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], route: str
) -> None:
    signs_in(monkeypatch, roof.issuer)
    roof.instead[route] = [refusal(500, "internal_error")]
    assert main(["login", "--name", "work"]) == 1
    last = capsys.readouterr().err.splitlines()[-1]
    assert "is paired" in last and "jay doctor --name work" in last and "signed in" in last


@pytest.mark.parametrize("command", [["login"], ["machine", "code", "--project", "billing"]])
def test_an_invitation_that_waits_says_who_has_to_act(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    signs_in(monkeypatch, roof.issuer)
    route = "laptops" if command == ["login"] else "codes"
    roof.instead[route] = [refusal(403, "invitation_waiting")]
    assert main(command) == 1
    last = capsys.readouterr().err.splitlines()[-1]
    assert "owner" in last and "same command again" in last


@pytest.mark.parametrize("waiting", [False, True])
def test_one_more_invitation_that_waits_is_said_at_the_end(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], waiting: bool
) -> None:
    roof.waiting = waiting
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert ("invitation" in last and "owner" in last) == waiting


@pytest.mark.parametrize("code", ["sdk_off", "licence_ended"])
def test_a_refused_laptop_is_told_why_in_words(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code: str
) -> None:
    roof.instead["laptops"] = [refusal(403, code)]
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 1
    assert _access.SAY[code] in capsys.readouterr().err


@pytest.mark.parametrize("args", [["login"], ["machine", "code", "--project", "billing"]])
@pytest.mark.parametrize("typed", ["n", "", None])
def test_whose_sign_in_came_back_is_confirmed_before_anything_is_told_jay(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    typed: str | None,
) -> None:
    """A second user of this computer can read the address the browser was opened at, and come
    back with their own account: only the person can tell whose it is.
    """
    signs_in(monkeypatch, roof.issuer)
    monkeypatch.setattr(sys, "stdin", None if typed is None else io.StringIO(typed))
    assert main(args) == 1
    out, err = capsys.readouterr()
    assert EMAIL in err and "Is that you?" in err and not out
    assert [call.kind for call in roof.stub.calls] == ["GET /sdk/v1/sign-in"]
    assert key_files(tmp_path) == []
