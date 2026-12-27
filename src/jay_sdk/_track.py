"""One run: its start, what the program tells of it, its end."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import quote

from ._errors import JayError, Stopped
from ._reading import SHORT

if TYPE_CHECKING:
    from ._client import Answer, Jay, _Line
    from ._disk import Disk

_T = TypeVar("_T")

# The contract's limits.
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
NOTE_LENGTH = 200
MAX_COST = Decimal("99999999.9999")
MAX_AGE = timedelta(days=7)
# Of what waited, per run: the key has 60 calls a minute, and the runs' own come first.
# shortcut: ten reports that Jay neither takes nor refuses for good hold back the rest until
# they age out; count only what got through if that is seen.
_MAX_SENT = 10
_CODE = re.compile(r"[a-z0-9_]{1,64}")
# Our own arithmetic, whatever the program set for its decimals.
_DECIMALS = Context(prec=40, rounding=ROUND_HALF_UP)
_FOUR_PLACES = Decimal("0.0001")
# The refusals that prove no stop holds: while one does, every start Jay can read says so.
_NO_STOP = {
    (401, "key_revoked"),
    (401, "key_expired"),
    (403, "sdk_off"),
    (404, "program_unknown"),
    (409, "run_ended"),
    (422, "too_old"),
}

_log = logging.getLogger("jay_sdk")


def _say(level: int, message: str, *args: object) -> None:
    # A handler or filter of the program's that fails must not fail the program's work.
    with suppress(Exception):
        _log.log(level, message, *args)


def wait_for(thread: threading.Thread, seconds: float, line: _Line | None = None) -> None:
    """`thread.join`, in the program's own thread, or until `line` is cut.

    What comes out of the wait was raised by the program (a signal handler of its own, such as
    a time limit), never by us: our errors stay in our threads. It is marked, so that no catch
    of ours takes it.
    """
    # shortcut: the moments between the waits are still inside those catches, and a limit that
    # lands there is taken for a bug of ours; widen this if it is ever seen.
    end = time.monotonic() + seconds
    try:
        # In short waits: Windows neither hears Ctrl-C in a long one, nor wakes the thread that
        # reads from a line that was cut. That thread ends at the line's own time.
        while thread.is_alive() and (left := end - time.monotonic()) > 0:
            thread.join(min(left, SHORT))
            if line is not None and line.late:
                thread.join(SHORT)
                return
    except BaseException as theirs:
        theirs.__dict__["jay_theirs"] = True
        raise


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_at_the_end(started: datetime) -> datetime:
    return max(_now(), started)  # the clock may have been set back meanwhile


def _refused_for_good(answer: Answer) -> bool:
    """Jay's own no. A proxy's error page carries no code, and what it turned away waits."""
    code = (answer.body or {}).get("code")
    if not 400 <= answer.status < 500 or answer.status in (408, 429):  # 408: it came too late
        return False
    return isinstance(code, str) and _CODE.fullmatch(code) is not None


def _stops(answer: Answer, run_id: str) -> bool:
    """Jay's own stop: a 200 that names this run. Nothing else is one, whatever it says."""
    body = answer.body or {}
    return answer.status == 200 and body.get("run_id") == run_id and body.get("stopped") is True


def holds(text: str, key: str, secret: str) -> bool:
    """Whether `text` has the key in it, or its secret."""
    return (key != "" and key in text) or (len(secret) >= 8 and secret in text)


def _without_a_cut_off_end(note: str, word: str) -> str:
    """`note` without an ending that is the beginning of `word`."""
    lengths = range(len(word) - 1, 0, -1)
    return note[: len(note) - next((n for n in lengths if note.endswith(word[:n])), 0)]


def _clean(note: str) -> str:
    return "".join(
        " " if c in "\t\n\r" else c
        for c in note
        if c in "\t\n\r" or unicodedata.category(c) not in ("Cc", "Cf", "Cs")
    )


class Run:
    """The run in progress: what the program itself tells of it."""

    def __init__(self, run_id: str) -> None:
        self.id = run_id
        self._note: str | None = None
        # shortcut: every cost is kept until the end (appending is thread-safe without a
        # lock); keep a locked total if a run ever records millions.
        self._costs: list[Decimal] = []

    def note(self, text: str) -> None:
        """A short line for people, with no customer data. The last one counts."""
        if isinstance(text, str):
            self._note = text
        else:
            _say(logging.WARNING, "jay: a note that is not text was left out")

    def cost(self, *, usd: Decimal | int | float | str) -> None:
        """What a part of the run cost, in US dollars. Costs add up."""
        try:
            # A float by its shortest form, so that 0.1 is 0.1 and not its binary tail.
            amount = Decimal(float.__repr__(usd) if isinstance(usd, float) else str(usd))
            taken = amount.is_finite() and 0 <= amount <= MAX_COST
        except Exception:  # whatever was given, the work goes on
            taken = False
        if taken:
            self._costs.append(amount)  # -0.0 loses its sign in the sum
        else:
            message = "jay: a cost that is not a number from 0 to %s was left out"
            _say(logging.WARNING, message, MAX_COST)

    def _told(self, key: str, secret: str) -> dict[str, str]:
        told: dict[str, str] = {}
        if self._note is not None:
            # No more of a note is walked than can matter: a key that begins before the cut
            # ends within this.
            part = self._note[: NOTE_LENGTH + max(NOTE_LENGTH, len(key))]
            note = _clean(part)
            # Looked for after the cleaning, which could join a split key, and before the cut,
            # which could leave half of one.
            if holds(note, key, secret):
                _say(logging.WARNING, "jay: a note that holds the report key was left out")
                note = ""
            elif len(part) < len(self._note):
                # Where many hidden characters were taken out, the part's own end comes into
                # the cut, and it may be the beginning of a key.
                note = _without_a_cut_off_end(_without_a_cut_off_end(note, key), secret)
            if note:
                told["note"] = note[:NOTE_LENGTH]
        if costs := list(self._costs):
            total = Decimal(0)
            for amount in costs:
                total = _DECIMALS.add(total, amount)
            exponent = total.as_tuple().exponent
            if isinstance(exponent, int) and exponent < -4:
                total = total.quantize(_FOUR_PLACES, context=_DECIMALS)
            if total <= MAX_COST:
                told["cost_usd"] = f"{total:f}"
            else:
                _say(logging.WARNING, "jay: the run's cost is over %s and was left out", MAX_COST)
        return told


class Tracked(AbstractContextManager[Run]):
    """What `Jay.track` returns. Nothing in it may change what the block itself does."""

    def __init__(self, jay: Jay, program: str, run_id: str | None) -> None:
        self._jay = jay
        self._program = program
        self._run_id = run_id
        self._run: Run | None = None
        self._warned: set[str] = set()
        self._heard = False  # Jay answered this run's start, so it is there to take the rest
        self._kept: Path | None = None  # this run's start, waiting

    def __enter__(self) -> Run:
        if self._run is not None:
            raise RuntimeError("a track() block is entered once: call track() for each run")
        given, holds_key = self._run_id, self._jay._holds_key
        valid = given is None or (
            isinstance(given, str) and RUN_ID.fullmatch(given) is not None and not holds_key(given)
        )
        run = self._run = Run(given if given is not None and valid else str(uuid.uuid4()))
        self._pid = os.getpid()
        self._started = _now()
        deadline = time.monotonic() + self._jay._timeout
        stop = False
        since = None  # when Jay last said stop, if this answer says nothing of it
        refused: JayError | None = None
        request_id = None
        self._named = False
        try:
            program = self._program
            # The key given as the program would be in the address, which gets logged.
            self._named = isinstance(program, str) and program != "" and not holds_key(program)
            if not self._named:
                refused = self._warn(
                    "invalid_report", "program is not a program's name; nothing is reported"
                )
            elif not valid:
                refused = self._warn(
                    "invalid_report", "run_id is not one Jay takes; another was made"
                )
            if self._named and (refused is None or not self._jay._strict):
                start = {"run_id": run.id, "started_at": self._started.isoformat()}
                answer = self._jay._post(self._path(), start)
                body = answer.body or {}
                stop = _stops(answer, run.id)
                request_id = answer.request_id
                go_on = answer.status == 200 and body.get("stopped") is False
                self._heard = stop or go_on
                if not self._heard:
                    refused = self._failed("start", answer)
                since = self._remember(answer, start, stop, go_on, refused, deadline)
        except Exception as bug:
            self._bug(bug)
        if stop:
            self._end("stopped")
            raise Stopped("Jay asks this program to stop", "stopped", request_id)
        if since is not None:
            # No report of it: the run never began, and Jay asked nothing this time.
            message = f"Jay asked this program to stop (from its last answer, at {since})"
            raise Stopped(message, "stopped")
        if refused is not None and self._jay._strict:
            raise refused
        return run

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if os.getpid() != self._pid:
            return  # a forked child leaving the block: the run is its parent's
        refused = self._end(outcome_of(exc))
        # Never in the place of the work's own exception.
        if refused is not None and exc is None and self._jay._strict:
            raise refused

    def _path(self) -> str:
        return f"/sdk/v1/programs/{quote(self._program, safe='')}/runs"

    def _end(self, outcome: str) -> JayError | None:
        """Report the end; the error to raise if Jay refused it."""
        assert self._run is not None
        if not self._named:
            return None
        deadline = time.monotonic() + self._jay._timeout
        try:
            ended = _now_at_the_end(self._started)
            payload: dict[str, Any] = {"outcome": outcome, "ended_at": ended.isoformat()}
            # Jay refuses an end whose start is further back than this; a start it got is kept.
            if ended - self._started <= MAX_AGE:
                payload["started_at"] = self._started.isoformat()
            if told := self._run._told(self._jay._key, self._jay._secret):
                payload["told"] = told
            answer = self._jay._post(f"{self._path()}/{self._run.id}/end", payload)
            delivered = answer.status == 200 and isinstance((answer.body or {}).get("outcome"), str)
            refused = None if delivered else self._failed("end", answer)
            self._settle(answer, delivered, payload, deadline)
            self._tell_of_dropped()
            return refused
        except Exception as bug:
            self._bug(bug)
            return None

    def _tell_of_dropped(self) -> None:
        """Once a run, at its end: how many waiting reports were given up unsent."""
        disk = self._jay._disk
        if disk is None:
            return
        many = 0
        with suppress(IndexError):  # one by one: other runs take from the same list
            while True:
                disk.dropped.pop()
                many += 1
        if many:
            text = f"{many} waiting report(s) dropped unsent: over seven days old, or over 200"
            self._warn("reports_dropped", text)

    def _on_disk(self, deadline: float, job: Callable[[Disk], _T]) -> _T | None:
        disk = self._jay._disk
        if disk is None:
            return None
        return disk.within(deadline - time.monotonic(), lambda: job(disk))

    def _report(self, body: dict[str, Any]) -> dict[str, Any]:
        assert self._run is not None
        return {"program": self._program, "run_id": self._run.id, "body": body}

    def _remember(
        self,
        answer: Answer,
        start: dict[str, str],
        stop: bool,
        go_on: bool,
        refused: JayError | None,
        deadline: float,
    ) -> str | None:
        """Keep what the start's answer says of a stop, and the start itself if it must wait.

        Returns when Jay last said stop, if that still holds and this answer does not say.
        """
        code = (answer.body or {}).get("code")
        no_stop = go_on or (isinstance(code, str) and (answer.status, code) in _NO_STOP)
        # A start waits only if its work runs and Jay has not refused it for good.
        waits = not (refused and self._jay._strict) and not _refused_for_good(answer)

        def job(disk: Disk) -> str | None:
            if stop or no_stop:
                disk.set_stopped(self._program, stop)
            since = None if stop or no_stop else disk.stopped(self._program)
            if since is None and not stop and not go_on and waits:
                self._kept = disk.keep(self._report(start))
            return since

        return self._on_disk(deadline, job)

    def _settle(
        self, answer: Answer, delivered: bool, end: dict[str, Any], deadline: float
    ) -> None:
        """After the end: keep it for later, or send what waited, within the end's own time."""

        def job(disk: Disk) -> None:
            if not delivered and not _refused_for_good(answer):
                disk.keep(self._report(end))
                return
            if delivered and self._kept is not None:
                disk.drop(self._kept)  # the end carried all of it
            if self._heard:
                self._send_waiting(disk, deadline)

        self._on_disk(deadline, job)

    def _send_waiting(self, disk: Disk, deadline: float) -> None:
        """Oldest first, a few, until Jay gives no answer or asks to wait."""
        sent = 0
        for path, report in disk.waiting():
            if report["program"] != self._program:
                continue
            left = deadline - time.monotonic()
            if left <= 0 or sent == _MAX_SENT:
                return
            sent += 1
            body = report["body"]
            end = "outcome" in body
            where = f"{self._path()}/{report['run_id']}/end" if end else self._path()
            answer = self._jay._post(where, body, left)
            got = answer.body or {}
            if end:
                delivered = answer.status == 200 and isinstance(got.get("outcome"), str)
            elif _stops(answer, report["run_id"]):
                disk.set_stopped(self._program, True)
                delivered = True
            else:
                delivered = answer.status == 200 and got.get("stopped") is False
            if not delivered:
                if answer.status in (0, 429):
                    return
                if not _refused_for_good(answer):
                    continue  # it waits, and holds up nothing behind it
                self._failed("waiting " + ("end" if end else "start"), answer)
            disk.drop(path)

    def _failed(self, what: str, answer: Answer) -> JayError | None:
        """Warn of a report that did not get through; the error to raise if it was refused."""
        body = answer.body or {}
        code = self._jay._safe(body.get("code"))
        if answer.status == 0:
            code = "no_answer"
        elif code is None or not _CODE.fullmatch(code):
            code = "unreadable_answer" if answer.status == 200 else f"http_{answer.status}"
        message = body.get("message")
        if not isinstance(message, str) or "jrp_" in message or self._jay._holds_key(message):
            message = ""
        text = f"the {what} of the run was not reported"
        if message:
            text += f" ({message[:200]!r})"
        if answer.status == 0:
            text += f" ({answer.why})"
        error = self._warn(code, text, answer.request_id)
        # No answer, 408, or 500 and above, is Jay, or the way to it, being at fault, and 429 is
        # Jay being busy: never a reason to stop the work, even with `strict`. Anything else (a
        # refusal, a redirect) means something is set up wrong, and setting up is when that
        # must be seen.
        return error if 0 < answer.status < 500 and answer.status not in (408, 429) else None

    def _warn(self, code: str, text: str, request_id: str | None = None) -> JayError:
        # Nothing of the caller's runs here: no `__str__` or `__repr__` of what was given.
        given = self._program
        hidden = not isinstance(given, str) or self._jay._holds_key(given)
        program = "?" if hidden else given
        message = f"jay: {str.__repr__(program)}: {code}: {text}"
        if request_id:
            message += f" [request {request_id}]"
        # One warning a run for one cause: a refused key is refused at the end too.
        _say(logging.DEBUG if code in self._warned else logging.WARNING, "%s", message)
        self._warned.add(code)
        return JayError(message, code, request_id)

    def _bug(self, bug: Exception) -> None:
        """Called from inside the `except` that caught it."""
        if "jay_theirs" in bug.__dict__:
            raise  # the program's own, which came out of a wait
        # The name alone: an error's text may hold what must not be in a log.
        self._warn("internal_error", f"the report failed inside jay_sdk: {type(bug).__name__}")


def outcome_of(exc: BaseException | None) -> str:
    """The outcome of a run whose block `exc` left, or nothing did."""
    # GeneratorExit is a failure too: the block did not reach its end, and a consumer that had
    # enough cannot be told from one that died.
    if exc is None or (isinstance(exc, SystemExit) and _exit_was_clean(exc.code)):
        return "succeeded"
    return "stopped" if isinstance(exc, Stopped) else "failed"


def _exit_was_clean(code: object) -> bool:
    return code is None or (isinstance(code, int) and code == 0)
