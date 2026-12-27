"""`jay doctor`: the first thing that is wrong, and what to do about it."""

import json
import socket
import subprocess
import sys
import time
from email.utils import formatdate
from pathlib import Path
from typing import Any

import pytest
from cli import key_files, saved, signs_in, types
from issuer import ACCESS, ID
from paired import pair
from roof import EMAIL, Roof, project
from server import KEY, Reply, refusal

from jay_sdk import _keys
from jay_sdk._cli import main

ORDER = ["address", "tls", "clock", "pairing", "machine", "who", "project", "licence"]


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "dev-box")


@pytest.fixture
def laptop(roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Roof:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    capsys.readouterr()
    roof.stub.calls.clear()
    return roof


no_modes = pytest.mark.skipif(sys.platform == "win32", reason="no modes there")


def doctor(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, list[dict[str, Any]]]:
    ended = main(["doctor", "--json", *args])
    said = json.loads(capsys.readouterr().out)
    assert said["ok"] == (ended == 0)
    return ended, said["checks"]


def wrong(
    capsys: pytest.CaptureFixture[str], name: str, code: str, *args: str, ends: int = 1
) -> str:
    """The last check is the one that failed, and every one before it held."""
    ended, checks = doctor(capsys, *args)
    last = checks[-1]
    assert (ended, last["name"], last["ok"], last["code"]) == (ends, name, False, code), checks
    assert all(check["ok"] for check in checks[:-1])
    assert [c["name"] for c in checks] == ORDER[: len(checks)] or name in ("project", "licence")
    return str(last["say"])


def test_all_is_well(laptop: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    ended, checks = doctor(capsys)
    assert ended == 0 and [c["name"] for c in checks] == ORDER
    assert all(set(c) == {"name", "ok", "code", "say"} and c["ok"] for c in checks)
    said = " ".join(c["say"] for c in checks)
    for word in (EMAIL, "dev-box", "billing", "Acme", "test", "2027-01-31"):
        assert word in said
    [proof] = [c.body for c in laptop.stub.calls if "assertion" in c.body]
    assert "copy" not in proof  # a token to look with: it takes no place
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert EMAIL in out and len(out.splitlines()) == len(ORDER)


@pytest.mark.parametrize(
    ("address", "code", "ends"),
    [
        ("", "no_answer", 1),
        ("http://jay.example", "bad_address", 2),
        ("http://127.0.0.1:9", "no_answer", 1),
    ],
)
def test_the_address(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    address: str,
    code: str,
    ends: int,
) -> None:
    monkeypatch.setenv("JAY_BASE_URL", address)
    wrong(capsys, "address", code, ends=ends)


def test_an_address_that_is_not_jay(roof: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    roof.instead["sign-in"] = [Reply(404, b"<html>nothing here</html>")]
    wrong(capsys, "address", "not_jay")


def test_tls(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JAY_BASE_URL", roof.stub.url.replace("http:", "https:"))
    assert "SSL" in wrong(capsys, "tls", "tls")


def test_the_clock(roof: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    late = {"Date": formatdate(time.time() + 90, usegmt=True)}
    roof.instead["sign-in"] = [Reply(200, vars(roof.issuer.where).copy(), late)]
    say = wrong(capsys, "clock", "clock_off")
    assert say.count("T") >= 2 and "Jay's time" in say and "this machine's" in say


def test_the_clock_as_the_token_finds_it(laptop: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    laptop.ahead = 600
    say = wrong(capsys, "machine", "clock_off")
    assert "Jay's time" in say and "this machine's" in say


def test_no_pairing_says_how_to_pair(roof: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    say = wrong(capsys, "pairing", "not_paired")
    assert "jay login" in say and "jay machine enroll" in say


def test_a_report_key_alone_is_enough_to_report(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JAY_REPORT_KEY", KEY)
    ended, checks = doctor(capsys)
    assert ended == 0 and [c["name"] for c in checks] == ORDER[:4]
    assert "can report" in checks[-1]["say"] and KEY not in checks[-1]["say"]
    assert [call.kind for call in roof.stub.calls] == ["GET /sdk/v1/sign-in"]  # no run is sent


def test_several_pairings_are_named(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("one", "two"):
        types(monkeypatch, laptop.code())
        assert main(["machine", "enroll", "--name", name]) == 0
    laptop.type_fingerprints()
    capsys.readouterr()
    ended, checks = doctor(capsys)  # the host's own is taken
    assert ended == 0 and "dev-box" in checks[-3]["say"]
    monkeypatch.setattr(socket, "gethostname", lambda: "elsewhere")
    say = wrong(capsys, "pairing", "which_pairing", ends=2)
    assert "--name" in say and "one" in say and "two" in say
    assert doctor(capsys, "--name", "two")[0] == 0
    assert "jay machine enroll" in wrong(capsys, "pairing", "not_paired", "--name", "three")


@no_modes
def test_a_key_file_others_can_read(
    laptop: Roof, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key_files(tmp_path)[0].chmod(0o644)
    assert "0600" in wrong(capsys, "pairing", "key_file", ends=2)


def test_a_pairing_that_was_never_finished(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    roof.lose.add("enroll")
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 1
    capsys.readouterr()
    assert "jay machine enroll" in wrong(capsys, "pairing", "unfinished")


@pytest.mark.parametrize("environment", ["test", "live"])
def test_a_server_that_waits_for_its_fingerprint(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environment: str,
) -> None:
    types(monkeypatch, roof.code(environment))
    assert main(["machine", "enroll"]) == 0
    capsys.readouterr()
    say = wrong(capsys, "machine", "machine_waiting")
    assert "for `live` by the company's owner" in say
    assert "for `test` by whoever of the company may make its code" in say
    assert "from an outside firm, send it to the company" in say
    assert _keys.fingerprint(roof.open_machines()[0]["key"]) in say


def test_a_server_whose_one_copy_is_running_is_looked_at_all_the_same(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 0
    capsys.readouterr()
    roof.type_fingerprints()
    [machine] = roof.open_machines()
    roof.running.add(machine["id"])
    ended, checks = doctor(capsys)
    assert ended == 0 and [c["name"] for c in checks] == ORDER


@pytest.mark.parametrize("code", ["machine_closed", "another_copy", "unauthenticated"])
def test_the_machines_state(laptop: Roof, capsys: pytest.CaptureFixture[str], code: str) -> None:
    reply = refusal(409 if code == "another_copy" else 403, code)
    reply.headers["Retry-After"] = "90"
    laptop.instead["token"] = [reply]
    say = wrong(capsys, "machine", code)
    assert ("90 seconds" in say) == (code == "another_copy")
    if code == "machine_closed":
        for part in ("no longer pair it", "somebody who may pairs it again", "firm's licence"):
            assert part in say


def test_who_i_am(laptop: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    laptop.instead["me"] = [refusal(403, "machine_closed")]
    wrong(capsys, "who", "machine_closed")


def test_no_project(laptop: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    laptop.projects = []
    assert "adds you to a project" in wrong(capsys, "project", "no_project")


@pytest.mark.parametrize("state", ["project_closed", "sdk_off", "stopped", "something_new"])
def test_the_project(laptop: Roof, capsys: pytest.CaptureFixture[str], state: str) -> None:
    laptop.projects = [project("billing"), project("stock", state, environment="live")]
    say = wrong(capsys, "project", state)
    assert "stock" in say and "live" in say


def test_the_licence_and_its_last_day(laptop: Roof, capsys: pytest.CaptureFixture[str]) -> None:
    laptop.projects = [project("billing", "licence_ended", licence_last_day="2026-02-03")]
    said = wrong(capsys, "licence", "licence_ended")
    # a consultancy's server: the day is its own licence's, so nothing here names the company's
    assert "2026-02-03" in said and "company" not in said


def test_no_secret_is_in_what_the_doctor_says(
    laptop: Roof, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    said = ""
    for args in (["doctor"], ["doctor", "--json"]):
        assert main(args) == 0
        said += "".join(capsys.readouterr())
    proofs = [c.body["assertion"] for c in laptop.stub.calls if "assertion" in c.body]
    assert len(proofs) == 2
    for secret in (ACCESS, ID, saved(tmp_path)["private"], *proofs, *laptop.issued):
        assert secret not in said


def test_the_doctor_works_without_the_extra(laptop: Roof, tmp_path: Path) -> None:
    code = "import sys\nsys.modules['cryptography'] = None\nimport jay_sdk\n"
    code += "from jay_sdk._cli import main\nsys.exit(main(['doctor', '--json']))"

    def run() -> tuple[int, dict[str, Any]]:
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=30
        )
        assert "Traceback" not in done.stderr, done.stderr
        return done.returncode, json.loads(done.stdout)["checks"][-1]

    ended, last = run()
    assert (ended, last["code"]) == (2, "no_extra") and 'the "cli" extra' in last["say"]
    key_files(tmp_path)[0].unlink()
    ended, last = run()
    assert (ended, last["code"]) == (1, "not_paired")


@pytest.mark.parametrize("name", ["dev-box", "another"])
def test_a_report_key_does_not_pass_for_a_pairing_that_was_named(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    monkeypatch.setenv("JAY_REPORT_KEY", KEY)
    wrong(capsys, "pairing", "not_paired", "--name", name)


@pytest.mark.parametrize(
    ("spoil", "word"),
    [
        pytest.param("rights", "0600", marks=no_modes),
        ("content", "whole"),
    ],
)
def test_a_report_key_does_not_skip_a_file_that_cannot_be_used(
    laptop: Roof,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    spoil: str,
    word: str,
) -> None:
    monkeypatch.setenv("JAY_REPORT_KEY", KEY)
    monkeypatch.setattr(socket, "gethostname", lambda: "elsewhere")
    [path] = key_files(tmp_path)
    if spoil == "rights":
        path.chmod(0o644)
    else:
        path.write_text("{")
    say = wrong(capsys, "pairing", "key_file", ends=2)
    assert word in say and str(path) in say


@pytest.mark.parametrize(
    ("reading", "areas", "say"),
    [
        ("open", ["Sales", "Stock"], "reads: Sales, Stock"),
        ("open", [], "nothing is given to it to read yet"),
        ("closed", [], "reading is closed: the company's owner opens it in Jay"),
        (
            "sample",
            ["Sales"],
            "(Sales), not the company's; an agent that names `data`, `queries` or",
        ),
    ],
)
def test_it_says_what_each_project_reads(
    laptop: Roof,
    capsys: pytest.CaptureFixture[str],
    reading: str,
    areas: list[str],
    say: str,
) -> None:
    laptop.projects = [project(reading=reading, areas=areas), project("stock", areas=["Depot"])]
    ended, checks = doctor(capsys)
    lines = [c["say"] for c in checks if c["name"] == "project"]
    assert ended == 0 and say in lines[0] and "reads: Depot" in lines[1]


@pytest.mark.parametrize(
    ("kind", "action", "how"),
    [("laptop", None, ""), ("server", "run", "real rows need a `--live` pairing")],
)
def test_made_up_rows_are_not_read_past(
    roof: Roof, capsys: pytest.CaptureFixture[str], kind: str, action: str | None, how: str
) -> None:
    pair(roof, kind=kind, action=action)
    roof.projects = [project(reading="sample", areas=["Sales"])]
    ended, checks = doctor(capsys)
    [line] = [c for c in checks if c["name"] == "project"]
    assert (ended, line["ok"], line["code"]) == (0, True, "made_up_rows")
    assert "not the company's" in line["say"] and how in line["say"]
    assert how or "--live" not in line["say"]
    assert main(["doctor"]) == 0
    [marked] = [x for x in capsys.readouterr().out.splitlines() if x.startswith("!!")]
    assert "made-up rows" in marked


@pytest.mark.parametrize("reading", ["closed", "open", "sample"])
def test_a_serving_server_reads_nothing_whatever_the_owner_did(
    roof: Roof, capsys: pytest.CaptureFixture[str], reading: str
) -> None:
    pair(roof, kind="server", action="serve")
    roof.projects = [project(reading=reading, areas=[])]
    ended, checks = doctor(capsys)
    [line] = [c for c in checks if c["name"] == "project"]
    assert (ended, line["code"]) == (0, "ok")
    assert "serves functions and reads nothing" in line["say"]
    assert "`jay machine code --run`" in line["say"] and "owner" not in line["say"]


@pytest.mark.parametrize(
    ("kind", "theirs", "lines"),
    [("server", "morning-box", 1), ("server", "dev-box", 0), ("laptop", "morning-box", 0)],
)
def test_a_servers_two_names_are_said_where_they_differ(
    roof: Roof, capsys: pytest.CaptureFixture[str], kind: str, theirs: str, lines: int
) -> None:
    pair(roof, kind=kind)["name"] = theirs
    ended, checks = doctor(capsys)
    said = [c["say"] for c in checks if c["name"] == "name"]
    assert ended == 0 and len(said) == lines
    if lines:
        assert said == [
            "Jay shows this server as morning-box; on this machine the pairing is dev-box "
            "(`JAY_MACHINE`)"
        ]


def test_a_jay_that_does_not_say_what_is_read(
    laptop: Roof, capsys: pytest.CaptureFixture[str]
) -> None:
    old = {k: v for k, v in project().items() if k not in ("reading", "areas")}
    machine = {"name": "dev-box", "kind": "laptop", "ends_at": "2027-01-01T00:00:00Z"}
    laptop.instead["me"] = [Reply(body={"machine": machine, "person": None, "projects": [old]})]
    ended, checks = doctor(capsys)
    [line] = [c["say"] for c in checks if c["name"] == "project"]
    assert ended == 0 and line == "billing (Acme), test: open"
