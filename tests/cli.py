"""What the tests of the commands share: a browser, the key files, and `jay` as a process."""

import io
import json
import os
import signal
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from issuer import Issuer, back, browser

from jay_sdk import _keys

if sys.platform == "win32":
    _APART, _CTRL_C = subprocess.CREATE_NEW_PROCESS_GROUP, signal.CTRL_BREAK_EVENT
else:
    _APART, _CTRL_C = 0, signal.SIGINT

# the child hears Ctrl-C whatever its parent does with it; on Windows one process is sent
# Ctrl-Break alone, which is made the same here
_MAIN = (
    "import signal, sys\n"
    "heard = signal.SIGBREAK if sys.platform == 'win32' else signal.SIGINT\n"
    "signal.signal(heard, signal.default_int_handler)\n"
    "from jay_sdk._cli import main\n"
    "sys.exit(main())\n"
)


def signs_in(
    monkeypatch: pytest.MonkeyPatch,
    issuer: Issuer,
    play: Callable[[str, str, str], object] = back,
) -> None:
    monkeypatch.setattr(webbrowser, "open", browser(issuer, play))
    monkeypatch.setattr(sys, "stdin", _Yes())  # the person says that the account is theirs


class _Yes(io.StringIO):
    def readline(self, size: int | None = -1) -> str:  # type: ignore[override]
        return "y\n"


def types(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text + "\n"))


def key_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "state").rglob("*.json"))


def saved(tmp_path: Path) -> dict[str, Any]:
    [path] = key_files(tmp_path)
    data: dict[str, Any] = json.loads(path.read_bytes())
    return data


def state_base() -> Path:
    return Path(os.environ["JAY_STATE_DIR"])


def pairings(address: str) -> list[str]:
    return _keys.names(state_base(), address)


def start(*args: str, before: str = "", **env: str) -> "subprocess.Popen[str]":
    return subprocess.Popen(
        [sys.executable, "-c", before + _MAIN, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **env},
        creationflags=_APART,
    )


def until(true: Callable[[], object]) -> None:
    deadline = time.monotonic() + 20
    while not true():
        assert time.monotonic() < deadline, "it never came"
        time.sleep(0.02)


def interrupt(process: "subprocess.Popen[str]") -> tuple[int, str]:
    process.send_signal(_CTRL_C)
    out, err = process.communicate(timeout=20)
    return process.returncode, out + err
