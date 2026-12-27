"""`FakeJay().agents`: a task for an agent, played from the script, and found again."""

from __future__ import annotations

import logging
import math
import uuid
from typing import TYPE_CHECKING, Any

from ._agent import Agent
from ._agent_data import Event, Question, Turn, _Snap
from ._agent_run import _ENDED, AgentRun, Agents
from ._errors import Refused
from ._fake_agent import _FakeRun, _no
from ._reading import Cut
from ._script import Step
from ._sizes import MAX_TASK, words_taken
from ._track import _say

if TYPE_CHECKING:
    from .testing import FakeJay

_judged_said = False  # the line about figures, said once in a process


class FakeAgents(Agents):
    def __init__(self, jay: FakeJay) -> None:
        self._fake = jay

    def _run(
        self,
        agent: Agent[Any] | str,
        task: str,
        key: str | None,
        cut: Cut,
        conversation: str | None = None,
    ) -> AgentRun:
        global _judged_said
        fake = self._fake
        assert isinstance(agent, Agent), "FakeJay plays a script for an Agent object, not a slug"
        assert fake._scripts, "FakeJay has no script: FakeJay().script([...])"
        words_taken(str(task), MAX_TASK, "a task")
        key = key or uuid.uuid4().hex
        conversation = conversation and conversation.lower()  # as Jay: an id in either case
        if key in fake._tasks:  # as Jay: the task that is there, whatever the agent is now
            said, run, asked = fake._tasks[key]
            # Jay's order: its words, then a conversation that was erased, then which one.
            erased = asked is not None and run.conversation is None
            if erased and said == str(task) and conversation is not None:
                raise _no("conversation_unknown", 404)
            if said != str(task) or not (erased or conversation in (asked, run.conversation)):
                raise Refused("the key stands for another task", "key_used", status=409)
            return _Seen(run, agent)
        further = conversation not in (None, "new")
        if further:
            self._mine(conversation, agent.slug)
            if fake._talks[str(conversation)][-1].state not in _ENDED:
                raise _no("conversation_busy", 409)
        script = fake._next_script()
        _declared_all(agent, script)
        steps, why = list(script), None
        if anews := [at for at, step in enumerate(steps) if step.what == "anew"]:
            assert anews == [0] and further, (
                "anew is the first step of a further task of a conversation"
            )
            why = steps.pop(0).given
        talk = str(uuid.uuid4()) if conversation == "new" else conversation
        run = _FakeRun(agent, steps, talk, why)
        fake._begun += 1  # only a task that begins takes its steps
        if talk:
            fake._talks.setdefault(talk, []).append(run)
        if fake._later:
            run._leave()
        else:
            run._play()
        if not _judged_said:
            _judged_said = True
            _say(logging.WARNING, "jay: FakeJay judges no figure of a result")
        fake._tasks[key] = (str(task), run, conversation)
        return run

    def _get(self, run_id: str, cut: Cut) -> AgentRun:
        for _, run, _ in self._fake._tasks.values():
            if run.id == run_id:
                return _Seen(run, None)  # by an id: plain data, as Jay gives it
        raise Refused("Jay has no such task of this program", "agent_run_unknown", status=404)

    def _mine(self, ident: str | None, slug: str | None) -> None:
        runs = self._fake._talks.get(str(ident))
        if not runs or (slug and runs[-1]._declared.slug != slug):
            raise _no("conversation_unknown", 404)

    def _erase(self, ident: str, cut: Cut) -> None:
        ident = ident.lower()
        self._mine(ident, None)
        for run in self._fake._talks.pop(ident):
            run._erase()


def _declared_all(agent: Agent[Any], steps: list[Step]) -> None:
    """A step that uses what the agent does not declare is told before anything runs."""
    declared = agent.definition()
    abilities = {one["name"] for one in declared["abilities"]}
    skills = {one["name"] for one in declared.get("skills", ())}
    lines = len(declared.get("done_when", ()))
    for step in steps:
        if step.what == "reads_skill":
            assert step.given in skills, f"{agent.slug} has no skill {step.given}"
        elif step.what == "makes_report":
            assert "reports" in abilities, f"{agent.slug} does not use reports, and makes no report"
        elif step.what == "uses":
            name = step.given[0]
            assert name not in ("data", "queries", "ask_person"), f"for {name} write reads or asks"
            assert name in abilities, f"the script uses {name}, which {agent.slug} does not use"
        elif step.what == "judges":
            assert lines, f"the script judges, and {agent.slug} has no done_when"
            assert step.given == ("not_read",) or len(step.given) == lines, (
                f"judges says a verdict for each of the {lines} lines of done_when"
            )


class _Seen(AgentRun):
    """Another object of a task that is there: it reads the result by the agent it was asked
    for with, and everything else is the task's own.
    """

    def __init__(self, task: _FakeRun, agent: Agent[Any] | None) -> None:
        self._of, self._agent, self._release = task, agent, None
        self._told, self._goes_on = 0, False

    @property
    def _snap(self) -> _Snap:  # type: ignore[override]
        return self._of._snap

    def _refresh(self, cut: Cut, until: float = 0.0) -> None:
        self._of._refresh(cut)

    def _batch(
        self, after: int, cut: Cut, until: float = math.inf
    ) -> tuple[list[Event], int, bool]:
        return self._of._batch(after, cut, until)

    def _wait(self, timeout: float | None, cut: Cut) -> None:
        self._of._wait(timeout, cut)

    def _transcript(self, cut: Cut) -> list[Turn]:
        return self._of._transcript(cut)

    def _stop(self, cut: Cut) -> None:
        self._of._stop(cut)

    def _say(self, words: str, cut: Cut) -> None:
        self._of._say(words, cut)

    def _download(self, ident: str, format: str, lang: str | None, cut: Cut) -> bytes:
        return self._of._download(ident, format, lang, cut)

    def _answer(self, question: Question | str, said: str | bool, cut: Cut) -> bool:
        return self._of._answer(question, said, cut)
