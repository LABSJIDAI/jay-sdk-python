"""What a task that has ended gives: its result as the developer's class, or why it has none.
No value of a result goes into an error's words.
"""

from __future__ import annotations

from typing import Any

from ._agent import Agent, _known
from ._agent_data import _Snap
from ._errors import ClosedKinds, JayError, Line, NotMet, RunFailed, RunStopped
from ._values import Wrong

OPEN_IT = (
    "Ask the company's owner to open it on the project's page, or run the agent from the same "
    "laptop with `jay dev`"
)
_REASONS = {
    "no_server": "no server of the agent's version took it in time, or the company stayed busy "
    "for a day",
    "policy_refused": "the company's rules keep a kind of data it needs from every model",
    "model_refused": "the model would not go on with it",
    "going_round": "it made the same call over and over, or no call",
    "check_broke": "a check of the agent could not be run, or broke: your server's log says why",
}


def _loaded(agent: Agent[Any] | None, data: Any) -> Any:
    """`data` as the agent's class. What does not fit is refused by its field alone, and stays
    in reach as the error's `data`.
    """
    if agent is None:
        return data
    try:
        return agent._output.load(data)
    except Wrong as wrong:
        path = f"{_known(agent._output.schema, wrong.path)}: " if wrong.path else ""
        why = f"{path}{wrong.wanted}"
    except Exception as failure:  # the class's own rule; its words may hold a value
        why = type(failure).__name__
    name = getattr(agent._class, "__name__", "the output class")
    no = JayError(f"the result does not fit {name}: {why}", "result_does_not_fit")
    no.data = data  # type: ignore[attr-defined]
    data = None  # no value stays in the traceback's frames
    raise no


def _where(line: Line, schema: dict[str, Any] | None) -> str:
    """A line's place with no value in it: a map's key in a field's name is data."""
    if not line.field:
        return line.check or "?"
    if schema is not None:
        return _known(schema, line.field)
    first, dot, _ = line.field.partition(".")
    return f"{first}.*" if dot else first


def _why(snap: _Snap, schema: dict[str, Any] | None) -> JayError:
    """Why a task that has ended has no result."""
    if snap.state == "not_met":
        lines = snap.unfinished["lines"] if snap.unfinished else ()
        where = ", ".join(_where(one, schema) for one in lines)
        said = f"the result of task {snap.id} does not hold: {where}; .lines holds the words"
        return NotMet(said, lines)
    if snap.state == "stopped":
        return RunStopped(f"the task {snap.id} was stopped", "stopped")
    if snap.reason == "closed_kinds":
        said = f"these kinds of data may not go to this project: {', '.join(snap.kinds)}"
        if not snap.kinds:  # the company's rules have no row for the project
            said = "none of the company's data may go to this project yet"
        no = ClosedKinds(f"{said} (task {snap.id}). {OPEN_IT}", "closed_kinds")
        no.kinds = snap.kinds
        return no
    reason = snap.reason or snap.state
    said = f"the task {snap.id} failed ({reason})"
    words = _REASONS.get(reason)
    if reason == "check_broke" and snap.check:
        words = f"the check {snap.check} of the agent could not be run, or broke: "
        words += "your server's log says why"
    if words:
        said += f": {words}"
    if limit := {"too_many_steps": "steps", "too_many_hours": "hours"}.get(reason):
        high = f"of {snap.limits[limit]} {limit}" if limit in snap.limits else f"of {limit}"
        said += f": it reached its limit {high}; Limits({limit}=...) of the agent holds it"
    return RunFailed(said, reason)
