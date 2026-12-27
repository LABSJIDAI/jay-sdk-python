"""What holds for every command: how it ends, what it never prints, what it needs installed."""

import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from cli import interrupt, key_files, signs_in, start, types, until
from issuer import ACCESS, ID, REFRESH, back, closed
from roof import Roof
from server import ACCESS_CONTRACT, KEY, Stub, refusal

from jay_sdk import _access
from jay_sdk._cli import main

CONTRACTS_CODES = sorted(
    set(ACCESS_CONTRACT["codes"]).union(
        *(codes for r in ACCESS_CONTRACT["routes"].values() for codes in r["refuses"].values())
    )
)


@pytest.mark.parametrize("code", CONTRACTS_CODES)
def test_every_code_of_the_contract_has_a_sentence(code: str) -> None:
    assert _access.SAY.get(code)


def test_a_code_nobody_knows_is_shown_with_the_requests_id(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    roof.instead["laptops"] = [refusal(418, "brand_new_code", "req-77")]
    assert main(["login"]) == 1
    err = capsys.readouterr().err
    last = err.splitlines()[-1]
    assert last == "jay: Jay refused: brand_new_code (request req-77)"


@pytest.mark.parametrize("address", ["http://jay.example", "not an address"])
def test_an_address_that_will_not_do_ends_with_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], address: str
) -> None:
    monkeypatch.setenv("JAY_BASE_URL", address)
    assert main(["login"]) == 2
    assert "JAY_BASE_URL" in capsys.readouterr().err


@pytest.mark.parametrize("args", [["login"], ["machine", "enroll"]])
def test_a_name_that_will_not_do_ends_with_2(roof: Roof, args: list[str]) -> None:
    with pytest.raises(SystemExit) as ended:
        main([*args, "--name", "../x"])
    assert ended.value.code == 2
    assert roof.stub.calls == []


@pytest.mark.parametrize(
    "point", ["sign-in", "browser", "exchange", "laptops", "token", "me", "codes", "enroll", "code"]
)
def test_ctrl_c_at_each_wait_ends_with_130_and_no_traceback(
    roof: Roof, tmp_path: Path, point: str
) -> None:
    opened = tmp_path / "address"
    script = tmp_path / "browser.py"
    script.write_text(
        "import pathlib, sys\n"
        f"new = pathlib.Path({str(opened)!r} + '.new')\n"
        "new.write_text(sys.argv[1])\n"
        f"new.replace({str(opened)!r})\n"
    )
    env = {"BROWSER": f"{Path(sys.executable).as_posix()} {script.as_posix()} %s"}
    enrolls = point in ("enroll", "code")
    args = ["machine", "enroll"] if enrolls else ["login"]
    if point == "codes":
        args = ["machine", "code", "--project", "billing"]
    roof.silent.add(point)
    release = threading.Event()
    if point == "exchange":

        def held() -> None:
            release.wait(30)

        roof.issuer.on_token = held
    before = ""
    if point == "code":  # it says when it has begun to read
        before = (
            "import sys\n"
            "class Said:\n"
            "    isatty = lambda self: False\n"
            "    def readline(self):\n"
            "        print('reading', file=sys.stderr, flush=True)\n"
            "        return sys.__stdin__.readline()\n"
            "sys.stdin = Said()\n"
        )
    process = start(*args, before=before, **env)
    try:
        if not enrolls:  # the person's yes, read once the browser has come back
            assert process.stdin is not None
            process.stdin.write("y\n")
            process.stdin.flush()
        if point == "enroll":
            assert process.stdin is not None
            process.stdin.write(roof.code() + "\n")
            process.stdin.flush()
        if point not in ("sign-in", "enroll", "code"):
            until(opened.exists)
            if point != "browser":
                back(*roof.issuer.authorize(opened.read_text()))
        if point == "exchange":
            until(lambda: roof.issuer.forms)
        elif point == "code":
            assert process.stderr is not None
            assert process.stderr.readline().startswith("jay: Jay's address")
            assert process.stderr.readline() == "reading\n"
        elif point != "browser":
            until(lambda: any(c.kind.endswith(point) for c in roof.stub.calls))
        ended, said = interrupt(process)
    finally:
        process.kill()
        release.set()
    assert (ended, "Traceback" in said) == (130, False), said
    if opened.exists():
        asked = dict(re.findall(r"(redirect_uri)=([^&]+)", opened.read_text()))
        assert closed(asked["redirect_uri"].replace("%3A", ":").replace("%2F", "/"))


def test_nothing_secret_is_in_any_output_file_or_process_list(
    roof: Roof,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    signs_in(monkeypatch, roof.issuer)
    assert main(["login", "--name", "lap"]) == 0
    roof.instead["laptops"] = [refusal(401, "sign_in_again")]
    assert main(["login", "--name", "lap"]) == 1
    said = "".join(capfd.readouterr())
    assert main(["machine", "code", "--project", "billing"]) == 0
    code, err = capfd.readouterr()
    code = code.strip()
    said += err
    types(monkeypatch, code)
    assert main(["machine", "enroll", "--name", "srv"]) == 0
    roof.instead["enroll"] = [refusal(401, "code_refused", code)]  # even as a request's id
    types(monkeypatch, code)
    assert main(["machine", "enroll", "--name", "srv2"]) == 1
    roof.silent.add("enroll")
    process = start("machine", "enroll", "--name", "waits")
    try:
        assert process.stdin is not None
        process.stdin.write(code + "\n")
        process.stdin.flush()
        until(lambda: sum(c.kind.endswith("enroll") for c in roof.stub.calls) == 3)
        if sys.platform != "win32":
            said += subprocess.run(
                ["ps", "-ww", "-o", "args=", "-p", str(process.pid)], capture_output=True, text=True
            ).stdout
        said += interrupt(process)[1]
    finally:
        process.kill()
    said += "".join(capfd.readouterr()) + caplog.text
    proofs = [c.body["assertion"] for c in roof.stub.calls if "assertion" in c.body]
    privates = [json.loads(path.read_bytes())["private"] for path in key_files(tmp_path)]
    assert proofs and roof.issued and len(privates) >= 3
    secrets = [code, ACCESS, ID, REFRESH, *proofs, *roof.issued]
    for secret in secrets + privates:
        assert secret not in said
    kept = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    for secret in secrets:
        assert secret.encode() not in kept


def _without_cryptography(code: str, **env: str) -> "subprocess.CompletedProcess[str]":
    import os

    return subprocess.run(
        [sys.executable, "-c", "import sys\nsys.modules['cryptography'] = None\n" + code],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, **env},
    )


@pytest.mark.parametrize(
    "args", [["login"], ["machine", "code", "--project", "p"], ["machine", "enroll"]]
)
def test_without_the_extra_a_command_says_what_to_install(stub: Stub, args: list[str]) -> None:
    done = _without_cryptography(
        f"from jay_sdk._cli import main\nsys.exit(main({args!r}))", JAY_BASE_URL=stub.url
    )
    assert done.returncode == 2, done.stderr
    assert 'the "cli" extra' in done.stderr and "Traceback" not in done.stderr
    assert stub.calls == []


def test_track_works_without_the_extra(stub: Stub) -> None:
    done = _without_cryptography(
        "from jay_sdk import Jay\n"
        "with Jay(strict=True).track('finance__night') as run:\n"
        "    pass\n",
        JAY_BASE_URL=stub.url,
        JAY_REPORT_KEY=KEY,
    )
    assert done.returncode == 0, done.stderr
    assert [call.kind for call in stub.calls] == ["start", "end"]


def test_the_command_is_installed() -> None:
    command = Path(sys.executable).with_name("jay")
    done = subprocess.run([command, "--help"], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and "login" in done.stdout and "machine" in done.stdout


@pytest.mark.parametrize("point", ["sign-in", "token", "me"])
def test_the_doctor_interrupted_ends_with_130_and_no_traceback(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    roof.stub.calls.clear()
    roof.silent.add(point)
    process = start("doctor")
    try:
        until(lambda: any(c.kind.endswith(point) for c in roof.stub.calls))
        ended, said = interrupt(process)
    finally:
        process.kill()
    assert (ended, "Traceback" in said) == (130, False), said


def test_a_listener_that_cannot_be_opened_is_not_blamed_on_the_state_folder(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def taken(state: str) -> None:
        raise PermissionError

    monkeypatch.setattr("jay_sdk._sign_in._Listener", taken)
    assert main(["login"]) == 1
    err = capsys.readouterr().err
    assert "127.0.0.1" in err and "PermissionError" in err and "state folder" not in err


def test_a_state_folder_that_cannot_be_written_is_named_as_such(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "no space")

    monkeypatch.setattr("jay_sdk._keys.write_whole", full)
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 2
    assert "state folder" in capsys.readouterr().err


@pytest.mark.parametrize("args", [["--help"], ["doctor"], ["doctor", "--json"]])
def test_an_output_that_is_closed_on_it_ends_quietly(
    roof: Roof, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    signs_in(monkeypatch, roof.issuer)
    assert main(["login"]) == 0
    with start(*args) as process:
        assert process.stdout is not None and process.stderr is not None
        process.stdout.close()  # as `| head` does
        err = process.stderr.read()
        process.wait(timeout=30)
    assert "Traceback" not in err and "Error" not in err and "state folder" not in err, err


def test_a_code_is_not_made_for_an_output_that_is_not_there(roof: Roof) -> None:
    done = subprocess.run(
        ["sh", "-c", 'exec "$0" -c "import sys; from jay_sdk._cli import main; '
         'sys.exit(main())" machine code --project billing >&-', sys.executable],
        capture_output=True,
        text=True,
        timeout=30,
    )  # fmt: skip
    assert done.returncode == 2 and "standard output" in done.stderr, done.stderr
    assert roof.stub.calls == []
