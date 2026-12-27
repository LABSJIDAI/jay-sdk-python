"""What is remembered on disk: reports that wait for Jay, and a stop that holds while it is away.

One folder for each address and key, the user's alone. A file is written beside and renamed,
so it is whole or not there. Never the key.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from ._track import MAX_AGE, RUN_ID, _say, wait_for

_T = TypeVar("_T")

_MAX_REPORTS = 200
_MAX_FILE = 4096
_MAX_LEFT = 4  # threads left behind on a disk that hangs
_FLOOR = 0.5  # seconds the disk gets even when Jay used up the whole time
# The time it happened in microseconds, then a start (0) before an end (1).
_REPORT = re.compile(r"(\d{20})-[01]-[0-9a-f]{32}\.json")
_TIME = re.compile(r"[0-9T:.+-]{1,40}")
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)

_warned = False


_UNUSABLE = (
    "jay: the state folder cannot be used (%s); reports do not wait there, "
    "and a stop is not remembered"
)
# The thread left behind may still write.
_SLOW = "jay: the state folder %s; reports may not wait there, and a stop may not be remembered"


def cannot(why: str, message: str = _UNUSABLE) -> None:
    """One warning in the process: a folder that fails does so on every run."""
    global _warned
    level = logging.DEBUG if _warned else logging.WARNING
    _warned = True
    _say(level, message, why)


def root(state_dir: str | os.PathLike[str] | None) -> Path:
    given = os.fspath(state_dir) if state_dir is not None else os.environ.get("JAY_STATE_DIR", "")
    if not given and os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
        given = os.path.join(local, "Jay")
    path = os.path.expanduser(given or "~/.local/state/jay")
    if path.startswith("~"):
        raise RuntimeError("no home folder")  # it would be made under the current one
    return Path(os.path.abspath(path))  # a later chdir changes nothing


def folder_for(base: Path, address: str, key_prefix: str) -> Path:
    """Apart for each company and address. Of the key, only the part Jay itself shows."""
    return base / hashlib.sha256(f"{address}\n{key_prefix}".encode()).hexdigest()[:32]


def owned(found: os.stat_result, *others: int) -> bool:
    """Whether it is this user's, or one of `others`'. Where there are no owners, it is."""
    return not hasattr(os, "geteuid") or found.st_uid in (os.geteuid(), *others)


def movable(found: os.stat_result) -> bool:
    """Whether anyone could move what is in this folder away."""
    return bool(found.st_mode & stat.S_IWOTH and not found.st_mode & stat.S_ISVTX)


def _let_go(job: Callable[[], _T]) -> _T:
    """`job`, again for 0.2 s while Windows refuses it: there a file that another program has
    open, if only to read it, is not removed or replaced, and one being removed is not opened.
    """
    for _ in range(10):
        try:
            return job()
        except PermissionError:
            if sys.platform != "win32":
                raise
            time.sleep(0.02)
    return job()


def write_whole(path: Path, data: bytes) -> None:
    """Written beside and renamed, so it is whole or not there, and the user's alone."""
    # who removes a key drops every file beside, this one too: then it is written again
    for _ in range(2):
        with suppress(FileNotFoundError):
            return _beside(path, data)
    _beside(path, data)


def _beside(path: Path, data: bytes) -> None:
    beside = path.with_name(f".{uuid.uuid4().hex}.tmp")
    handle = os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            if hasattr(os, "fchmod"):
                os.fchmod(file.fileno(), 0o600)  # whatever the umask took
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        _let_go(lambda: os.replace(beside, path))
    except BaseException:
        with suppress(OSError):
            os.unlink(beside)
        raise


def sweep(folder: Path, names: list[str], age: float = 3600) -> None:
    """Drop what a process that was killed while writing left `age` seconds or more ago."""
    for name in names:
        if name.endswith(".tmp"):
            with suppress(OSError):
                if not age or os.lstat(folder / name).st_mtime < time.time() - age:
                    os.unlink(folder / name)


class Disk:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._left: list[threading.Thread] = []
        self.dropped: list[str] = []  # names of reports given up for age or number, to be told

    def within(self, seconds: float, job: Callable[[], _T]) -> _T | None:
        """`job`, waited for `seconds` at most: a disk, or a network share, may hang."""
        self._left = [thread for thread in self._left if thread.is_alive()]
        if len(self._left) >= _MAX_LEFT:
            return None
        done: list[_T] = []

        def work() -> None:
            try:
                done.append(job())
            except Exception as failure:
                cannot(type(failure).__name__)

        thread = threading.Thread(target=work, name="jay-sdk-disk", daemon=True)
        thread.start()
        # a little over `seconds`: the job's own calls end at that moment
        wait_for(thread, max(seconds + 0.1, _FLOOR))
        if thread.is_alive():
            self._left.append(thread)
            cannot("did not answer in time", _SLOW)
        return done[0] if done else None

    def stopped(self, program: str) -> str | None:
        """When Jay last said the program is stopped, if it has not said otherwise since."""
        if not self._there(make=False):
            return None
        mark = self._mark(program)
        data = self._read(mark)
        if data is None:
            return None
        at = data.get("at")
        if data.get("program") == program and isinstance(at, str) and _TIME.fullmatch(at):
            return at
        self.drop(mark)
        return None

    def set_stopped(self, program: str, on: bool) -> None:
        if not self._there(make=on):
            return
        if on:
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _write(self._mark(program), {"program": program, "at": now})
        else:
            self.drop(self._mark(program))

    def keep(self, report: dict[str, Any]) -> Path:
        """`report` is `{program, run_id, body}`, the body as the contract takes it."""
        body = report["body"]
        end = "outcome" in body
        moment = datetime.fromisoformat(body["ended_at" if end else "started_at"])
        self._there(make=True)
        name = f"{int(moment.timestamp() * 1e6):020d}-{int(end)}-{uuid.uuid4().hex}.json"
        _write(self.folder / name, report)
        self._prune()
        return self.folder / name

    def waiting(self) -> list[tuple[Path, dict[str, Any]]]:
        """The reports not yet sent, in the order they happened."""
        if not self._there(make=False):
            return []
        found = []
        for name in self._prune():
            path = self.folder / name
            report = self._read(path)
            if report is None:
                continue
            if _is_report(report):
                found.append((path, report))
            else:
                self.drop(path)
        return found

    def drop(self, path: Path) -> bool:
        """Whether this call removed it."""
        try:
            _let_go(lambda: os.unlink(path))
        except FileNotFoundError:
            return False  # another process was first
        except OSError as failure:
            cannot(type(failure).__name__)
            return False
        return True

    def _mark(self, program: str) -> Path:
        name = hashlib.sha256(program.encode("utf-8", "surrogatepass")).hexdigest()[:32]
        return self.folder / f"stop-{name}.json"

    def _there(self, make: bool) -> bool:
        """Whether the folder is there to use; raises for one that is not safely ours."""
        base = self.folder.parent
        if make:
            base.parent.mkdir(parents=True, exist_ok=True)
        for path in (base, self.folder):
            if make:
                with suppress(FileExistsError):
                    os.mkdir(path, 0o700)
            try:
                found = os.lstat(path)
            except FileNotFoundError:
                return False
            if not stat.S_ISDIR(found.st_mode):  # a link too: it is not followed
                raise NotADirectoryError
            if not hasattr(os, "geteuid"):
                continue
            ours = path == self.folder
            if not owned(found, *(() if ours else (0,))):
                raise PermissionError
            if ours:
                if found.st_mode & 0o077:
                    os.chmod(path, 0o700)
            elif movable(found):
                raise PermissionError
        return True

    def _read(self, path: Path) -> dict[str, Any] | None:
        """A file of ours; one that is not is dropped."""
        try:
            found = os.lstat(path)
            if stat.S_ISREG(found.st_mode) and found.st_size <= _MAX_FILE:
                with os.fdopen(
                    _let_go(lambda: os.open(path, os.O_RDONLY | _NOFOLLOW)), "rb"
                ) as file:
                    raw = file.read(_MAX_FILE + 1)
                if len(raw) <= _MAX_FILE:
                    with suppress(ValueError, RecursionError):
                        data = json.loads(raw)
                        if isinstance(data, dict):
                            return data
        except FileNotFoundError:
            return None
        self.drop(path)
        return None

    def _prune(self) -> list[str]:
        """Drop what is over seven days or two hundred files; the names of the rest, in order."""
        names = os.listdir(self.folder)
        reports = sorted(name for name in names if _REPORT.fullmatch(name))
        oldest = (datetime.now(timezone.utc) - MAX_AGE).timestamp() * 1e6
        kept = [name for name in reports if int(name[:20]) >= oldest][-_MAX_REPORTS:]
        for name in set(reports).difference(kept):
            if self.drop(self.folder / name):
                self.dropped.append(name)
        sweep(self.folder, names)
        return kept


def _write(path: Path, data: dict[str, Any]) -> None:
    write_whole(path, json.dumps(data).encode())


def _is_report(report: dict[str, Any]) -> bool:
    program, run_id, body = report.get("program"), report.get("run_id"), report.get("body")
    # `run_id` goes into the address of an end
    return (
        isinstance(program, str)
        and isinstance(run_id, str)
        and RUN_ID.fullmatch(run_id) is not None
        and isinstance(body, dict)
        and (body.get("run_id") == run_id or isinstance(body.get("outcome"), str))
    )
