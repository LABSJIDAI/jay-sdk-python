"""Jay's public address is used where none is given."""

import subprocess
import sys
from pathlib import Path

import pytest
from cli import until
from paired import pair
from roof import Roof
from server import Stub
from serving import Serving, serving

from jay_sdk import Jay, JayError, _client, tool
from jay_sdk._access import Usage, address
from jay_sdk._cli import main

PUBLIC = "https://api.labsjidai.com"


def test_the_public_address_is_the_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the tests' own stand-in for it
    assert _client.DEFAULT_URL == PUBLIC


@pytest.mark.parametrize(
    ("given", "variable", "used"),
    [
        (None, None, "https://jay.invalid"),
        (None, "", "https://jay.invalid"),
        (None, "  ", "https://jay.invalid"),
        (None, "https://own.example/", "https://own.example"),
        ("https://passed.example", None, "https://passed.example"),
        ("https://passed.example", "https://own.example", "https://passed.example"),
        (" ", "https://own.example", "https://own.example"),
        ("\n", None, "https://jay.invalid"),
    ],
)
def test_what_is_given_wins(
    monkeypatch: pytest.MonkeyPatch, given: str | None, variable: str | None, used: str
) -> None:
    monkeypatch.delenv("JAY_BASE_URL")
    if variable is not None:
        monkeypatch.setenv("JAY_BASE_URL", variable)
    assert repr(Jay(base_url=given)).startswith(f"Jay(base_url={used!r},")
    assert repr(Jay(report_key="jrp_abc_x", base_url=given)).startswith(f"Jay(base_url={used!r},")
    if not (given or "").strip():
        assert address()[0] == used


def test_a_wrong_address_is_never_the_public_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JAY_BASE_URL", "http://jay.example")
    with pytest.raises(ValueError, match="JAY_BASE_URL"):
        Jay()
    with pytest.raises(Usage, match="JAY_BASE_URL"):
        address()


def test_a_pairing_made_elsewhere_is_not_sent_to_the_public_address(
    roof: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair(roof)
    other = Stub()  # stands for the public address
    try:
        monkeypatch.delenv("JAY_BASE_URL")
        monkeypatch.setattr(_client, "DEFAULT_URL", other.url)
        with pytest.raises(JayError) as caught:
            Jay().query("open_orders")
        assert caught.value.code == "not_paired"
        assert other.calls == [] and roof.stub.calls == []
    finally:
        other.close()


@pytest.mark.parametrize(
    "command",
    [["login"], ["machine", "enroll"], ["machine", "code", "--project", "p"], ["dev", "{file}"]],
)
def test_a_command_says_its_address_once(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    command: list[str],
) -> None:
    monkeypatch.delenv("JAY_BASE_URL")

    class Far(Exception):
        pass

    def far(*args: object, **more: object) -> None:
        raise Far

    program = tmp_path / "agent.py"
    program.write_text("", "utf-8")
    for target in ("_login.need_extra", "_machine.need_extra", "_dev.subprocess.Popen"):
        monkeypatch.setattr(f"jay_sdk.{target}", far)
    with pytest.raises(Far):
        main([word.format(file=program) for word in command])
    assert capsys.readouterr().err.count("https://jay.invalid") == 1


def test_doctor_says_its_address_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("JAY_BASE_URL")
    assert main(["doctor"]) == 1
    said = capsys.readouterr()
    assert (said.out + said.err).count("https://jay.invalid") == 1


@pytest.mark.parametrize(
    ("dev_said", "times"), [(None, 1), ("same", 0), ("https://own.example", 1)]
)
def test_serve_says_its_address_once(
    jay_side: Serving,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    dev_said: str | None,
    times: int,
) -> None:
    @tool(effect="read", returns=())
    def nothing() -> str:
        """Gives nothing."""
        return ""

    if dev_said:
        said = jay_side.stub.url if dev_said == "same" else dev_said
        monkeypatch.setenv("JAY_DEV_AT", said)
    caplog.set_level("INFO", "jay_sdk")
    with serving(jay_side, [nothing]):
        until(lambda: jay_side.given or "serving" in caplog.text)
    assert caplog.text.count(f"Jay's address is {jay_side.stub.url}") == times


def test_dev_gives_the_program_the_address_it_said(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Far(Exception):
        pass

    given: dict[str, str] = {}

    def far(command: list[str], env: dict[str, str]) -> None:
        given.update(env)
        raise Far

    program = tmp_path / "agent.py"
    program.write_text("", "utf-8")
    monkeypatch.setattr("jay_sdk._dev.subprocess.Popen", far)
    monkeypatch.setenv("JAY_BASE_URL", "https://own.example/")
    with pytest.raises(Far):
        main(["dev", str(program)])
    assert given["JAY_DEV_AT"] == "https://own.example"


def test_a_child_of_a_test_is_not_pointed_at_the_real_jay() -> None:
    said = subprocess.run(
        [sys.executable, "-c", "from jay_sdk import Jay; print(Jay())"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "Jay(base_url='http://127.0.0.1:9'," in said.stdout, said.stderr
