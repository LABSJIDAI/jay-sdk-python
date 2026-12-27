"""`jay machine code` and `jay machine enroll`."""

import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from cli import key_files, saved, signs_in, start, types
from issuer import back
from roof import Roof
from server import Call, Reply, refusal

from jay_sdk import _access, _keys
from jay_sdk._cli import main

CODE = r"mach_[0-9a-f]{8}_[A-Za-z0-9_-]{22}"


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "box.local")


def bodies(roof: Roof, route: str) -> list[dict[str, str]]:
    return [call.body for call in roof.stub.calls if call.kind.endswith(route)]


def test_the_code_alone_is_on_standard_output(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["machine", "code", "--project", "billing"]) == 0
    out, err = capfd.readouterr()
    assert re.fullmatch(CODE + r"\n", out)
    assert "test" in err and "serves functions, reads nothing" in err
    assert "jay machine enroll" in err
    [rows] = [line for line in err.splitlines() if "made-up" in line]
    assert "--live" in rows
    assert "whoever of the company may make its code types its fingerprint" in err
    assert out.strip() not in err
    [body] = bodies(roof, "codes")
    assert (body["project"], body["environment"], body["action"], body.get("name")) == (
        "billing",
        "test",
        "serve",
        None,
    )
    assert roof.issuer.asked[0]["prompt"] == "login"
    assert key_files(tmp_path) == []


def test_a_live_code_says_who_must_still_say_yes(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["machine", "code", "--project", "billing", "--live", "--run", "--name", "n"]) == 0
    err = capfd.readouterr().err
    assert "live" in err and "run" in err and "owner" in err and "fingerprint" in err
    assert "reads, asks and gives tasks" in err and "made-up" not in err
    [body] = bodies(roof, "codes")
    assert (body["environment"], body["action"], body["name"]) == ("live", "run", "n")


def test_several_projects_that_fit_are_listed_by_id(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    one = {"id": "4bb1c2a0-0000-4000-8000-000000000001", "slug": "billing"}
    which = {"code": "which_project", "message": "no"}
    which["projects"] = [{**one, "name": "Billing", "company": "Acme\x1b[2J"}]  # type: ignore[assignment]
    roof.instead["codes"] = [Reply(409, which)]
    assert main(["machine", "code", "--project", "billing"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and one["id"] in err and "Acme" in err and "\x1b" not in err


def test_enroll_writes_the_key_before_it_calls(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str | None, str, str]] = []
    answer = roof.enroll

    def enroll(call: Call) -> Reply:
        pairing = saved(tmp_path)
        seen.append((pairing["machine_id"], pairing["kind"], call.body["public_key"]))
        return answer(call)

    monkeypatch.setattr(roof, "enroll", enroll)
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 0
    [(machine, kind, public)] = seen
    pairing = _keys.read(tmp_path / "state", roof.stub.url, "box.local")
    assert pairing is not None and (machine, kind) == (None, "server")
    assert _keys.public(pairing) == public
    if sys.platform != "win32":
        assert stat.S_IMODE(key_files(tmp_path)[0].stat().st_mode) == 0o600


@pytest.mark.parametrize("environment", ["test", "live"])
def test_enroll_shows_the_fingerprint_and_what_comes_next(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environment: str,
) -> None:
    code = roof.code(environment)
    types(monkeypatch, f"  {code}  ")
    assert main(["machine", "enroll", "--name", "n"]) == 0
    out, err = capsys.readouterr()
    [machine] = roof.open_machines()
    assert _keys.fingerprint(machine["key"]) in out
    who = "whoever of the company may make its code"
    if environment == "live":
        who = "an owner of the company"
    assert f"after {who} types this fingerprint" in out
    assert "outside firm" in out and "not a secret" in out
    assert "jay doctor" in out and code not in out + err


def test_a_fingerprint_that_differs_leaves_no_pairing(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    answer = roof.enroll

    def enroll(call: Call) -> Reply:
        reply = answer(call)
        reply.body["fingerprint"] = "AAAAA-BBBBB-CCCCC-DDDDD"
        return reply

    monkeypatch.setattr(roof, "enroll", enroll)
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 1
    assert "fingerprint" in capsys.readouterr().err
    assert key_files(tmp_path) == []


def test_an_answer_lost_after_enroll_ends_with_one_pairing(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    code = roof.code()
    roof.lose.add("enroll")
    types(monkeypatch, code)
    assert main(["machine", "enroll"]) == 1
    types(monkeypatch, code)
    assert main(["machine", "enroll"]) == 0
    one, two = bodies(roof, "enroll")
    assert one["public_key"] == two["public_key"]
    [machine] = roof.open_machines()
    assert saved(tmp_path)["machine_id"] == machine["id"]


def test_a_new_code_gets_a_new_key(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    roof.lose.add("enroll")
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 1
    types(monkeypatch, roof.code())  # Jay would refuse the old key with it
    assert main(["machine", "enroll"]) == 0
    assert len(key_files(tmp_path)) == 1


def test_a_refused_code_leaves_the_former_pairing_as_it_was(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 0
    former = saved(tmp_path)
    roof.instead["enroll"] = [refusal(401, "code_refused")]
    types(monkeypatch, "mach_ffffffff_AAAAAAAAAAAAAAAAAAAAAA")
    assert main(["machine", "enroll"]) == 1
    assert saved(tmp_path) == former


def test_a_piped_code_is_read_and_an_empty_one_is_not_sent(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    types(monkeypatch, "")
    assert main(["machine", "enroll"]) == 2
    assert roof.stub.calls == []
    process = start("machine", "enroll")
    _, err = process.communicate(roof.code() + "\n", timeout=30)
    assert process.returncode == 0, err


@pytest.mark.parametrize(
    "args", [["machine", "enroll"], ["machine", "enroll", "--code"], ["login", "--token"]]
)
def test_no_code_or_token_is_an_argument_and_none_is_echoed(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = "mach_0000000a_SECRETSECRETSECRETSE12"
    with pytest.raises(SystemExit) as ended:
        main([*args, code])
    assert ended.value.code == 2
    assert "SECRET" not in "".join(capsys.readouterr())


def test_what_a_browser_says_is_not_in_the_code(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def chatty(to: str, state: str, code: str) -> None:
        os.write(1, b"Opening in existing browser session.\n")  # as a browser's own process does
        back(to, state, code)

    signs_in(monkeypatch, roof.issuer, chatty)
    assert main(["machine", "code", "--project", "billing"]) == 0
    out, err = capfd.readouterr()
    assert re.fullmatch(CODE + r"\n", out) and "existing browser" in err


@pytest.mark.parametrize("given", [None, b"\xff\xfe\n"])
def test_no_code_and_a_code_that_is_not_text_end_with_a_sentence(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    given: bytes | None,
) -> None:
    if given is None:  # Ctrl-D at the prompt

        def ended(prompt: str) -> str:
            raise EOFError

        monkeypatch.setattr("getpass.getpass", ended)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    else:
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(given), encoding="utf-8"))
    assert main(["machine", "enroll"]) == 2
    assert capsys.readouterr().err.startswith("jay: ")
    assert roof.stub.calls == [] and key_files(tmp_path) == []


@pytest.mark.parametrize(
    "given", ["hello", "jmt_0123456789ab_AAAAAAAAAAAAAAAAAAAAAA", "mach_0000000a_short"]
)
def test_what_is_not_shaped_like_a_code_is_neither_sent_nor_written(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, given: str
) -> None:
    types(monkeypatch, given)
    assert main(["machine", "enroll"]) == 2
    assert roof.stub.calls == [] and key_files(tmp_path) == []


def test_after_a_lost_answer_it_says_to_run_it_again_with_the_same_code(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    roof.lose.add("enroll")
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 1
    err = capsys.readouterr().err
    assert "the same command again with the same code" in err and "ten minutes" in err
    roof.instead["enroll"] = [refusal(401, "code_refused")]
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 1
    assert "same code" not in capsys.readouterr().err


def test_enrolling_over_a_pairing_says_what_changes_before_the_code_is_asked(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before: list[str] = []

    def asked(prompt: str) -> str:
        before.append(capsys.readouterr().err)
        return roof.code()

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", asked)
    assert main(["machine", "enroll"]) == 0
    assert main(["machine", "enroll"]) == 0
    first, second = before
    assert "new key" not in first
    for word in ("new key", "as soon as it is paired", "waits", "new fingerprint is typed"):
        assert word in second


@pytest.mark.parametrize("unreadable", [None, 7, "", "not a fingerprint"])
def test_an_answer_with_no_fingerprint_to_read_keeps_the_key(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    unreadable: object,
) -> None:
    answer = roof.enroll

    def enroll(call: Call) -> Reply:
        body = answer(call).body
        if unreadable is None:
            del body["fingerprint"]
        else:
            body["fingerprint"] = unreadable
        # as bytes, so that the stub's own check of its answers lets it pass
        return Reply(200, json.dumps(body).encode())

    code = roof.code()
    with monkeypatch.context() as patch:
        patch.setattr(roof, "enroll", enroll)
        patch.setattr(sys, "stdin", io.StringIO(code))
        assert main(["machine", "enroll"]) == 1
    err = capsys.readouterr().err
    assert "the same command again with the same code" in err and "differs" not in err
    types(monkeypatch, code)
    assert main(["machine", "enroll"]) == 0
    one, two = bodies(roof, "enroll")
    assert one["public_key"] == two["public_key"] and len(key_files(tmp_path)) == 1


def test_a_closed_standard_input_is_no_code(roof: Roof, tmp_path: Path) -> None:
    done = subprocess.run(
        ["sh", "-c", 'exec "$0" -c "$1" machine enroll <&-', sys.executable,
         "import sys; from jay_sdk._cli import main; sys.exit(main())"],
        capture_output=True,
        text=True,
        timeout=30,
    )  # fmt: skip
    assert done.returncode == 2 and "no code was given" in done.stderr, done.stderr
    assert "Traceback" not in done.stderr and roof.stub.calls == [] and key_files(tmp_path) == []


@pytest.mark.parametrize(
    "code, said",
    [
        (
            "limited_reach",
            ("cannot make a code for `live`", "owner", "colleague who sees all of it"),
        ),
        ("too_many_machines", ("one more server or project", "manages the company", "Jidai Labs")),
        ("environment_refused", ("owner of the company does it", "lets you", "on the project")),
    ],
)
def test_a_refused_code_says_what_is_refused_and_who_mends_it(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    code: str,
    said: tuple[str, ...],
) -> None:
    signs_in(monkeypatch, roof.issuer)
    roof.instead["codes"] = [refusal(403, code)]
    assert main(["machine", "code", "--project", "billing", "--live"]) == 1
    err = capsys.readouterr().err
    assert [part for part in said if part not in err] == []


def test_help_says_a_servers_name_without_one(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["machine", "code", "--help"])
    said = " ".join(capsys.readouterr().out.split())
    assert "the server's name (default: the server names itself)" in said


def test_a_narrowed_server_and_a_refused_code_each_say_their_own(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    roof.instead["codes"] = [refusal(403, "limited_reach")]
    assert main(["machine", "code", "--project", "billing", "--live"]) == 1
    assert "whoever paired" not in capsys.readouterr().err
    served = _access.SAY["limited_reach"]
    assert served.startswith("whoever paired this server now sees only a part")
    # read by a program that serves and by one that does not: it says neither goes on unasked
    assert "works again when" in served and "by itself" not in served


def test_help_says_which_pairing_reads(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["machine", "code", "--help"])
    said = " ".join(capsys.readouterr().out.split())
    assert "to read, ask and give tasks" in said and "serves functions and reads nothing" in said


def test_enroll_ends_by_saying_where_jays_name_is_seen(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    types(monkeypatch, roof.code())
    assert main(["machine", "enroll"]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert "`jay doctor`" in last and "the name Jay knows this server by" in last
