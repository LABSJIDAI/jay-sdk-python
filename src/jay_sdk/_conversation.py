"""A conversation with an agent, and a task's report as a file.

A file's bytes and name are contents: they are in no error, repr or log.
"""

from __future__ import annotations

import os
import stat
import sys
import threading
import uuid
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._agent import Agent
from ._agent_shown import shown
from ._ask import _WORD, unshown
from ._errors import Busy, Refused
from ._reading import Cut, UnshownBytes
from ._result import _bad

if TYPE_CHECKING:
    from ._agent_run import AgentRun, Agents

MAX_FILE = 64 * 1048576  # of a downloaded file
_FORMATS = ("pdf", "docx", "pptx")
_LANGUAGES = ("tr", "en")
_RESERVED = frozenset(("CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT")
                                                    for n in range(1, 10))))  # fmt: skip


class Conversation:
    """Tasks that go on with each other: `jay.agents.conversation(agent)`. `id` is None until
    its first task has begun; keep it to go on in another process.
    """

    def __init__(self, agents: Agents, agent: Agent[Any] | str, ident: str | None) -> None:
        if isinstance(agent, Agent) and not agent.definition().get("conversations"):
            why = (
                f"agent {agent.slug} was not declared with conversations=True: add it to Agent(...)"
            )
            raise Refused(why, "conversations_not_held", status=409)
        if ident is not None and (not isinstance(ident, str) or not _WORD.fullmatch(ident)):
            raise _bad("id", "is a conversation's id")
        self._agents, self._agent, self._id = agents, agent, ident
        self._first = threading.Lock()  # held while the run that gives it its id is on its way

    def __repr__(self) -> str:
        slug = self._agent.slug if isinstance(self._agent, Agent) else self._agent
        return f"Conversation(agent={slug!r}, id={self.id!r})"

    @property
    def id(self) -> str | None:
        return self._id

    def run(self, task: str, *, key: str | None = None) -> AgentRun:
        """As `jay.agents.run`: a task that goes on with what was said before it, unless its
        `anew` says why not. One at a time: a second is refused, `conversation_busy`.
        """
        task = unshown(task)  # the caller's own word for it is gone from this frame
        return shown(self._run(task, key, Cut()))

    def erase(self) -> None:
        """Jay drops its words, reads and results at once; a task at work in it is stopped."""
        self._erase(Cut())

    def _run(self, task: str, key: str | None, cut: Cut) -> AgentRun:
        if self._id is not None:  # Jay refuses a second one itself
            return self._agents._run(self._agent, task, key, cut, self._id)
        if not self._first.acquire(blocking=False):  # two "new" would be two conversations
            why = "the first task of this conversation is being begun: wait for that call"
            raise Busy(why, "conversation_busy", status=409)
        try:
            run = self._agents._run(self._agent, task, key, cut, self._id or "new")
            self._id = self._id or run.conversation
            return run
        finally:
            self._first.release()

    def _erase(self, cut: Cut) -> None:
        busy = self._first.locked()  # read before the id, which is set before the release
        if self._id is not None:
            self._agents._erase(self._id, cut)
        elif busy:  # "done" now, and the conversation would be made after it
            why = "the first task of this conversation is being begun: wait for that call"
            raise Busy(why, "conversation_busy", status=409)


class File:
    """A file of a task, of `run.files`. It is made when it is asked for, which takes a few
    seconds to a minute.
    """

    def __init__(self, run: AgentRun, ident: str, name: str) -> None:
        self._of, self._id, self.name = run, ident, name

    def __repr__(self) -> str:
        return f"File(id={self._id!r})"

    def save(
        self, path: str | os.PathLike[str], format: str = "pdf", lang: str | None = None
    ) -> Path:
        """Download it as `pdf`, `docx` or `pptx`, in `tr` or `en`, and give where it is. Without
        `lang` it is the language of the person the task was asked for, Turkish where nobody
        asked (a server's task). A folder takes it under its own name; a file that is there is
        replaced.
        """
        return self._save(path, format, lang, Cut())

    def _save(self, path: str | os.PathLike[str], format: str, lang: str | None, cut: Cut) -> Path:
        if format not in _FORMATS:
            raise _bad("format", "is pdf, docx or pptx")
        if lang is not None and lang not in _LANGUAGES:
            raise _bad("lang", "is tr or en")
        given = os.fspath(path)
        target = Path(given)
        folder = target.is_dir()
        if not folder and given.endswith(("/", os.sep)):
            raise _bad("path", "names a folder that is not there: make it first")
        if folder:
            target = target / _file_name(self.name, format)
        data = self._of._download(self._id, format, lang, cut)
        try:
            _replace(target, data)
            return target
        except OSError as error:
            failed = error.errno, error.strerror
        del target  # in a folder its name is Jay's: the error names what the caller gave
        raise OSError(*failed, given)


def _file_name(name: str, format: str) -> str:
    """Jay's name for it, fit for any disk: no way out of the folder, not hidden."""
    clean = "".join(one for one in name if one.isprintable() and one not in '/\\<>:"|?*')
    stem, dot, end = clean.rpartition(".")
    if dot and end.lower() in _FORMATS:
        clean = stem
    clean = clean.encode("utf-8", "ignore")[:200].decode("utf-8", "ignore").strip(" .")
    if clean.split(".")[0].rstrip().upper() in _RESERVED:
        clean = f"_{clean}"
    return f"{clean or 'report'}.{format}"


def _replace(target: Path, data: bytes) -> None:
    """Written beside and moved over: the target is the old file or the whole new one. One
    that was there keeps its mode; a new one is the user's alone.
    """
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode) & 0o777
    except FileNotFoundError:
        mode = 0o600
    beside = target.with_name(f".{uuid.uuid4().hex}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    handle = os.open(beside, flags, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            # Windows would make the copy read-only, and then neither move nor remove it.
            if sys.platform != "win32" and hasattr(os, "fchmod"):
                with suppress(OSError):  # a file system with no modes refuses it
                    os.fchmod(file.fileno(), mode)  # whatever the umask took
            file.write(UnshownBytes(data))
        os.replace(beside, target)
    except BaseException:
        with suppress(OSError):
            os.unlink(beside)
        raise
