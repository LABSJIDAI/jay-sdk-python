"""`jay dev FILE` and `jay call NAME 'JSON'`."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import quote

from . import _session
from ._access import Usage, address, plain, told
from ._agent import _RAN
from ._client import Jay
from ._errors import JayError, Refused
from ._session import copy_id
from ._tool import MAX_RESULT

WATCH_EVERY = 1.0
# a call may take 60 seconds, its end is tried 15 more, and `serve` finishes those it has
STOP_WAIT = 100.0
STOP_SAY = 3.0  # waiting longer than this is said
CALL_WAIT = 75.0  # Jay waits the tool's own time and 5 seconds
_SKIPPED = ("__pycache__", "node_modules", "site-packages")


def _files(folder: Path) -> dict[Path, tuple[int, int]]:
    """The Python files under `folder`, each with its time and size."""
    found = {}
    for where, folders, files in os.walk(folder):
        folders[:] = [
            name
            for name in folders
            if not name.startswith(".")
            and name not in _SKIPPED
            and not os.path.exists(os.path.join(where, name, "pyvenv.cfg"))
        ]
        for name in files:
            if name.endswith(".py"):
                path = Path(where, name)
                try:
                    stat = path.stat()
                except OSError:
                    continue  # gone meanwhile
                found[path] = (stat.st_mtime_ns, stat.st_size)
    return found


def _edited(listed: Path) -> list[tuple[str, tuple[int, int] | None]]:
    """The files the program named (an agent's instructions) that are no longer as it read them."""
    try:
        lines = listed.read_text("utf-8").splitlines()
    except (OSError, ValueError):
        return []
    edited = []
    for line in lines:
        mtime, _, rest = line.partition(" ")
        size, _, path = rest.partition(" ")
        if not path:
            continue  # the word that it used Jay
        try:
            stat = os.stat(path)
            now = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            now = None
        was = ("-", "-") if now is None else (str(now[0]), str(now[1]))
        if was != (mtime, size):
            edited.append((path, now))
    return edited


def _broken(paths: list[Path]) -> str | None:
    """Where the first of `paths` does not parse."""
    for path in paths:
        try:
            compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
        except SyntaxError as wrong:
            return f"{path.name}:{wrong.lineno}"
        except (OSError, ValueError):
            return path.name
    return None


def _stop(child: subprocess.Popen[bytes] | None) -> None:
    if child is None or child.poll() is not None:
        return
    child.terminate()  # `serve` finishes its calls and leaves; on Windows it ends at once
    try:
        try:
            child.wait(STOP_SAY)
        except subprocess.TimeoutExpired:
            _say("waiting for the version before to finish its calls")
            child.wait(STOP_WAIT - STOP_SAY)
    except subprocess.TimeoutExpired:
        child.kill()
    except BaseException:  # a second Ctrl-C: now
        child.kill()
        raise


def _interrupt(signum: int, frame: object) -> NoReturn:
    raise KeyboardInterrupt


def _say(words: str) -> None:
    print(f"jay dev: {words}", file=sys.stderr, flush=True)


def dev(file: str, name: str | None, project: str | None) -> int:
    program = Path(file).resolve()
    if not program.is_file():
        raise Usage(f"there is no file {file}")
    at = told()[0]
    # the same copy at every start, or Jay would refuse each as a second one
    env = {**os.environ, "JAY_COPY": copy_id(), "JAY_DEV_PID": str(os.getpid())}
    env["JAY_DEV_AT"] = at  # `serve` says its own only where it is another
    env["PYTHONUNBUFFERED"] = "1"  # its lines come at once into a pipe too
    env.update({k: v for k, v in (("JAY_MACHINE", name), ("JAY_PROJECT", project)) if v})
    seen: dict[Path, tuple[int, int]] | None = None
    started: dict[Path, tuple[int, int]] | None = None
    child: subprocess.Popen[bytes] | None = None
    seen_edited: list[tuple[str, tuple[int, int] | None]] = []
    handle, temporary = tempfile.mkstemp(prefix="jay-dev-")
    os.close(handle)
    listed = Path(temporary)
    env["JAY_DEV_WATCH"] = temporary
    former = signal.signal(signal.SIGTERM, _interrupt)
    try:
        while True:
            now = _files(program.parent)
            edited = _edited(listed)
            if now != seen or edited != seen_edited:
                seen, seen_edited = now, edited
                changed = (
                    [program]
                    if started is None
                    else [path for path in now if now[path] != started.get(path)]
                )
                if where := _broken(changed):
                    kept = "; the version before is still served" if child else ""
                    _say(f"{where} does not parse; waiting for a change{kept}")
                else:
                    _stop(child)
                    listed.write_text("", "utf-8")  # the new program names its own
                    seen_edited = []
                    child = subprocess.Popen([sys.executable, str(program)], env=env)
                    started = now
                    _say(f"started {program.name}")
            elif child is not None and child.poll() is not None:
                said = f"{program.name} ended ({child.returncode})"
                if not child.returncode and _RAN not in listed.read_text("utf-8").splitlines():
                    said += " without calling jay.serve or running an agent"
                _say(f"{said}; waiting for a change")
                child = None
            time.sleep(WATCH_EVERY)
    finally:
        _stop(child)
        signal.signal(signal.SIGTERM, former)
        listed.unlink(missing_ok=True)


def call(tool: str, arguments: str, name: str | None, project: str | None) -> int:
    given = _object(arguments)
    address()  # the same words as every command where it is wrong
    try:
        jay = Jay(machine=name, project=project)
    except ValueError as wrong:
        raise Usage(str(wrong)) from None
    try:
        session = _session.of(jay)
    except JayError as no:
        raise Usage(str(no)) from None
    try:
        path = f"/sdk/v1/tools/{quote(tool, safe='')}/try"
        body = json.dumps({"arguments": given}).encode()
        # a result of 64 KB with its envelope, however its text is written
        said = session.send(jay, "POST", path, body, wait=CALL_WAIT, most=4 * MAX_RESULT)
    finally:
        session.leave()
    try:
        outcome, error = said["outcome"], said["error"]
        digest, milliseconds, result = said["digest"], said["milliseconds"], said["result"]
    except KeyError:
        raise Refused("Jay's answer cannot be used", "bad_answer", status=200) from None
    took = f", {plain(milliseconds)} ms" if milliseconds is not None else ""
    print(f"version {plain(digest)[:12]}{took}", file=sys.stderr)
    if outcome != "done":
        # all of a `ToolError`'s words, which `plain` would cut
        shown = "".join(c if c.isprintable() else "?" for c in str(error)[:500])
        words = f": {shown}" if error else ""
        print(f"jay: the call ended: {plain(outcome)}{words}", file=sys.stderr)
        return 1
    print(_shown(result))
    return 0


def _object(text: str) -> dict[str, Any]:
    def never(word: str) -> NoReturn:
        raise ValueError(word)

    try:
        if text == "-" and sys.stdin:
            text = sys.stdin.read()  # what is not text raises a ValueError too
        given = json.loads(text, parse_constant=never)
    except (ValueError, RecursionError):
        given = None
    if not isinstance(given, dict):  # never repeated: it is what a person asks about
        raise Usage('the arguments are a JSON object, such as \'{"line": "3"}\'')
    return given


def _shown(result: object) -> str:
    """JSON for a terminal: nothing in it moves the cursor."""
    text = json.dumps(result, ensure_ascii=False, indent=2)
    return "".join(c if c.isprintable() or c == "\n" else json.dumps(c)[1:-1] for c in text)
