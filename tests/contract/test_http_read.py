"""The commands of the HTTP page for reading and asking, run as they are written."""

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from asking import WORDS, Asking, state, table
from issuer import Issuer
from paired import pair
from roof import Roof
from server import READ, Stub

from jay_sdk import _client, _disk

PAGE = (Path(__file__).parents[2] / "docs" / "http.md").read_text(encoding="utf-8")


def block(language: str, holding: str) -> str:
    found = re.findall(rf"^```{language}\n(.*?)^```$", PAGE, re.M | re.S)
    [one] = [source for source in found if holding in source]
    return str(one)


needs_curl = pytest.mark.skipif(
    not shutil.which("curl") or os.name == "nt", reason="needs sh and curl"
)


def run_with_a_token(roof: Roof, tmp_path: Path, holding: str, **variables: str) -> str:
    """The page's token script, then its commands that hold `holding`; what they printed."""
    pair(roof)
    [key_file] = _disk.root(None).glob("machines/*/*.json")
    assert "Save it as `jay_token.py`" in PAGE
    assert "python3 jay_token.py " in block("shell", "JAY_TOKEN=")
    script = tmp_path / "jay_token.py"
    script.write_text(block("python", "/sdk/v1/token"))
    token = subprocess.run(
        [sys.executable, str(script), str(key_file)], capture_output=True, text=True, timeout=30
    )
    assert token.returncode == 0, token.stderr
    # the page's lines, the file's glob and `python3` made this run's
    start = block("shell", "JAY_TOKEN=")
    start = start.replace("python3", shlex.quote(sys.executable))
    start = start.replace("jay_token.py ", f"{shlex.quote(str(script))} ")
    start = start.replace("~/.local/state/jay/machines/*/*.json", shlex.quote(str(key_file)))
    # an address the page writes itself never leaves this machine
    env = {**os.environ, "https_proxy": "http://127.0.0.1:9", **variables}
    done = subprocess.run(
        ["sh", "-e", "-c", start + block("shell", holding)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@needs_curl
def test_the_pages_token_and_read(roof: Roof, tmp_path: Path) -> None:
    assert '"rows"' in run_with_a_token(roof, tmp_path, "/read")
    assert len(roof.stub.of(READ)) == 1 and len(roof.left) == 1


@needs_curl
@pytest.mark.parametrize("variable", [None, "other"])
def test_the_pages_token_goes_to_the_pairings_own_address(
    roof: Roof, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str | None
) -> None:
    other = Stub()  # a third address, or the public one: it hears nothing
    try:
        monkeypatch.setattr(_client, "DEFAULT_URL", other.url)
        monkeypatch.delenv("JAY_BASE_URL")
        given = {"JAY_BASE_URL": other.url} if variable else {}
        assert '"rows"' in run_with_a_token(roof, tmp_path, "/read", **given)
        assert other.calls == []
    finally:
        other.close()


@needs_curl
def test_the_pages_question(
    stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    roof = Asking(stub, issuer)
    roof.states = [state(sets=[{"n": 1, "rows": 1}])]
    roof.tables["1"] = [table([["A-1", "2"]])]
    printed = run_with_a_token(roof, tmp_path, "/sdk/v1/runs")
    assert WORDS in printed and '"rows"' in printed
    assert len(roof.made) == 1 and len(roof.left) == 1
