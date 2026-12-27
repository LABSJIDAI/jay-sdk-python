"""What the package raises. No question, answer, row, value, token or key is ever in one."""

import dataclasses
from dataclasses import dataclass


class JayError(Exception):
    """A report Jay refused (raised only with `strict=True`), a stop, or a read with no rows."""

    # Every argument but the first has a default so that the error can be pickled.
    def __init__(self, message: str, code: str = "", request_id: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.request_id = request_id


class Stopped(JayError):
    """Jay asks the program not to do this work. Let it end the program."""


class NotWhole(JayError):
    """Rows were asked of a result that is not whole. `why`: rows, values, size or masked."""

    def __init__(self, message: str, why: str = "") -> None:
        super().__init__(message, "not_whole")
        self.why = why


class Refused(JayError):
    """Jay said no to a laptop or a server, or gave no answer that could be used.

    `status` is the answer's, 0 where there was none; `retry_after` is in seconds, where Jay
    said when to try again.
    """

    retry_after: int | None = None
    resent = False  # sent again after an answer that did not come

    def __init__(
        self, message: str, code: str = "", request_id: str | None = None, *, status: int = 0
    ) -> None:
        super().__init__(message, code, request_id)
        self.status = status


class UnverifiedAnswer(JayError):
    """Not every figure of the answer was found in what Jay read."""


class NoEvidence(JayError):
    """Jay read nothing the answer rests on."""


class ApprovalRequired(JayError):
    """The question needs a person's approval in Jay."""


class RunFailed(JayError):
    """The run ended with no answer: it failed, was cancelled, or ended as this version does
    not know. `code` says which.
    """


class NotReady(JayError):
    """The run had not ended in time. It goes on: the same `key` finds it."""

    run_id: str = ""


@dataclass(frozen=True)
class Line:
    """What a task's result did not meet: a `field` or a check's name. `says` may hold values."""

    field: str | None = dataclasses.field(repr=False)
    check: str | None
    says: str = dataclasses.field(default="", repr=False)
    # `shape`, `no_source`, `only_given`, `nothing_read`, `check`, `not_asked`, `not_held`,
    # `cant_tell`, `not_read` or a newer word
    why: str | None = None


class NotMet(JayError):
    """The task ended with a result that does not hold: `lines` say where.
    `run.unfinished_output` has the result.
    """

    def __init__(self, message: str, lines: tuple[Line, ...] = ()) -> None:
        super().__init__(message, "not_met")
        self.lines = lines


class RunStopped(JayError):
    """The task was stopped, so it has no result."""


class ToolError(Exception):
    """Raised by a tool's function: `words` go to Jay's agent, to act on. Keep customer data out."""

    def __init__(self, words: str) -> None:
        super().__init__(words[:500])
        self.words = words[:500]


class QueryUnknown(Refused):
    """No query of this key that the project may read."""


class WhichSystem(Refused):
    """Jay does not choose the query's system: give `system=` one of `systems`."""

    systems: tuple[str, ...] = ()


class WhichProject(Refused):
    """Several projects fit: give `project=` one of `projects`."""

    projects: tuple[str, ...] = ()


class InvalidArguments(Refused):
    """`parameter` is missing, unknown or of another type."""

    parameter: str = ""


class ClosedKinds(Refused):
    """A query or an answer gives `kinds` of data that may not leave for this project, or Jay
    refused a question.
    """

    kinds: tuple[str, ...] = ()


class Busy(Refused):
    """Not now: try again, after `retry_after` seconds where that is given."""


class NotAllowed(Refused):
    """This machine or project may not do this until someone changes that in Jay."""
