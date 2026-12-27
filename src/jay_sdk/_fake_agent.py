"""A task played from a script: `FakeJay().script([...])`. Nothing is asked of a model; the
developer's own functions and checks really run, and figures are not judged.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from typing import Any

from ._agent import Agent
from ._agent_data import Event, Question, Turn, _Snap
from ._agent_run import _ENDED, _YES_OR_NO, AgentRun
from ._ask import _late
from ._call import before_call, run_call, where
from ._errors import Line, Refused, ToolError
from ._hooks import own_copy
from ._judged import judged, untaken
from ._reading import Cut
from ._result import _bad
from ._script import Step
from ._shapes import ToolContext
from ._sizes import (
    MAX_ANSWER,
    MAX_QUESTION,
    every_value,
    question,
    rows_given,
    words_taken,
)
from ._tool import Tool
from ._track import _say
from ._values import Wrong, as_held

ROUNDS = 3  # times a result is sent back, as Jay does
JUDGED_CHARS = 64_000  # of a result and what people said: a longer one is not read, as in Jay
MAX_SAID = 2000  # characters of a line said to a task, and lines of one task
MOST_SAID = 20
YES, NO = (
    "\u00c7al\u0131\u015ft\u0131r",
    "\u00c7al\u0131\u015ft\u0131rma",
)  # Jay's own two choices before an `ask_first` call


def _no(code: str, status: int) -> Refused:
    """Jay's refusal, in the words the client says it in."""
    from ._access import _CLASS, SAY  # here: it loads the keys

    return _CLASS.get(code, Refused)(SAY[code], code, status=status)


def _empty_pdf() -> bytes:
    """One blank page."""
    parts = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>",
    ]
    made, at = bytearray(b"%PDF-1.4\n"), []
    for number, part in enumerate(parts, 1):
        at.append(len(made))
        made += b"%d 0 obj%s endobj\n" % (number, part)
    table = len(made)
    made += b"xref\n0 4\n0000000000 65535 f \n"
    made += b"".join(b"%010d 00000 n \n" % one for one in at)
    made += b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % table
    return bytes(made)


class _FakeRun(AgentRun):
    """An `AgentRun` whose Jay is the script."""

    def __init__(
        self, agent: Agent[Any], steps: list[Step], talk: str | None, anew: str | None
    ) -> None:
        snap = _Snap(
            id=str(uuid.uuid4()), agent=agent.slug, state="working", waits_for=None,
            wait_until=None, held_until=None, reason=None, question=None, steps=0,
            cost_usd=Decimal(0),
            figures=(), kinds=(), last_event=0, output=None, unfinished=None,
            limits=agent.definition()["limits"], conversation=talk,
        )  # fmt: skip
        super().__init__(None, snap, agent, None)  # type: ignore[arg-type]
        self._declared, self._steps = agent, steps
        self._held: Step | None = None  # an `ask_first` call that waits for its yes
        self._refused = False  # the open step had a call that was not run
        self._read: list[list[dict[str, Any]]] = []  # the rows of each read
        self._asked: list[dict[str, Any]] = []  # the questions of its own, as a check is told
        self._made: list[dict[str, Any]] = []  # its calls, likewise
        self._answers: dict[str, str] = {}  # question -> what answered it
        self._ids: set[str] = set()  # every question it has asked
        self._heard = 0  # the length of its questions and answers, as the second reading gets them
        self._log: list[Event] = []
        self._turns: list[Turn] = []
        self._back = 0  # times the result was sent back
        self._last: tuple[Any, tuple[Line, ...]] | None = None
        self._untaken: str | None = None  # why the last result was not taken
        self._sent_back = ""  # the lines of the class and the checks that last sent one back
        self._unread: tuple[Line, ...] = ()  # lines of done_when that the last result never met
        self._skills: set[str] = set()  # read so far
        self._lines = 0  # said to it
        self._pending: list[str] = []  # said, and read by no step
        self._report = b""  # the newest report's bytes
        self._later = self._due = False  # `FakeJay._later`, and steps that wait for a look
        self._why_anew = anew  # said once its first step has begun
        self._event("begun")

    def _leave(self) -> None:
        """Not played inside `run`: the next look plays it."""
        self._later = self._due = True
        self._snap = replace(self._snap, state="queued")

    def _look_on(self) -> None:
        if self._due and self.state not in _ENDED:
            self._due = False
            self._snap = replace(self._snap, state="working")
            self._play()

    def _event(self, kind: str, name: str | None = None, outcome: str | None = None) -> None:
        n = len(self._log) + 1
        step = self._snap.steps or None
        at = datetime.now(timezone.utc)
        self._log.append(Event(n, at, kind, step, name, None, None, outcome))
        self._snap = replace(self._snap, last_event=n)

    def _shut(self) -> None:
        """The open step's end, if one is open."""
        kinds = (one.kind for one in reversed(self._log) if one.kind.startswith("step_"))
        if next(kinds, "") == "step_begun":
            self._event("step_ended", outcome="calls_refused" if self._refused else "done")
        self._refused = False

    def _end(self, state: str, name: str | None = None, **more: Any) -> None:
        if not self._held:  # a task that ends at its call's yes ends no step, as Jay writes it
            self._shut()
        self._held = None
        self._snap = replace(
            self._snap, state=state, waits_for=None, wait_until=None, question=None, **more
        )
        self._event("ended", name)

    def _turn(self, who: str, text: object, name: str | None = None) -> None:
        self._turns.append(Turn(self._snap.steps, who, name, str(text)))

    def _play(self) -> None:
        """The steps, until the task has ended or waits for the program's answer."""
        while self._snap.state not in _ENDED:
            if not self._steps:
                self._no_more()
                return
            step = self._steps.pop(0)
            if step.what == "replies":
                assert self._snap.question, "the script replies, and the agent has asked nothing"
                choices = self._snap.question.choices
                said = step.given
                if isinstance(said, bool):
                    assert choices, "True or False replies to a question about a call"
                    said = choices[0 if said else 1]
                assert not choices or said in choices, "reply True or False to a call's question"
                long = "Jay takes an answer of 1 to 1,000 characters, not blank"
                assert choices or (said.strip() and len(said) <= MAX_ANSWER), long
                self._answered(said)
                continue
            if step.what == "no_answer":
                assert self._snap.question, "the script has no_answer, and the agent asked nothing"
                self._end("failed", reason="no_answer")
                continue
            assert not self._snap.question, (
                f"the script has {step!r} while the task waits for an answer"
            )
            if step.what == "costs":
                if self._spend(step.given):
                    return
                continue
            if self._snap.steps >= self._snap.limits["steps"]:
                self._steps = []
                self._end("failed", reason="too_many_steps")
                return
            self._snap = replace(self._snap, steps=self._snap.steps + 1, anew=self._why_anew)
            self._event("step_begun")
            self._hear()
            if step.what == "calls":
                self._call(step)
            elif step.what == "reads":
                rows, approved = step.given
                read = self._uses("queries") if approved else self._uses("data", "queries")
                self._read.append(rows)
                self._turn("jay", rows, read)
                self._event("called", f"jay:{read}")
            elif step.what == "reads_skill":
                self._skill(step.given)
            elif step.what == "uses":
                name, rows = step.given
                self._read.append(rows)
                self._turn("jay", rows, name)
                self._event("called", f"jay:{name}")
            elif step.what == "makes_report":
                self._make_report(*step.given)
            elif step.what == "asks":
                self._ask(*step.given)
            else:
                assert step.what == "gives", (
                    "judges follows a gives whose result passed the class and the checks"
                    + self._sent_back
                )
                self._give(step.given)
            if not self._held:  # a call that waits for its yes keeps its step open
                self._shut()
            after = self._steps[0].what if self._steps else ""
            if self._snap.question and after not in ("replies", "no_answer"):
                return
        assert not self._steps, f"the task has ended, and the script still has {self._steps[0]!r}"

    def _hear(self) -> None:
        """A step reads what was said since the one before it."""
        for words in self._pending:
            self._turn("task", words)
            self._heard += len(f"Program: {words}")
        self._pending = []
        self._snap = replace(self._snap, said_unread=0)

    def _make_report(self, name: str, data: bytes | None) -> None:
        self._uses("reports")
        self._report = _empty_pdf() if data is None else data
        self._snap = replace(self._snap, files=((str(uuid.uuid4()), name),))
        self._turn("jay", name, "reports")
        self._event("called", "jay:reports")

    def _say(self, words: str, cut: Cut) -> None:
        if self.state in _ENDED:
            raise _no("task_ended", 409)
        words_taken(words, MAX_SAID, "a line said to a task")
        if self._lines >= MOST_SAID:
            raise _no("too_many_said", 409)
        self._lines += 1
        self._pending.append(str(words))
        self._snap = replace(self._snap, said_unread=len(self._pending))
        self._event("said")
        self._look_on()  # as the client, which looks again

    def _download(self, ident: str, format: str, lang: str | None, cut: Cut) -> bytes:
        if ident not in (one for one, _ in self._snap.files):
            raise _no("file_unknown", 404)
        return self._report

    def _erase(self) -> None:
        """Its words and results go; a task at work ends `stopped`, `erased`."""
        if self.state not in _ENDED:
            self._steps = []
            self._end("stopped", reason="erased")
        self._snap = replace(self._snap, output=None, unfinished=None, files=(), conversation=None)
        self._turns, self._answers, self._pending, self._report = [], {}, [], b""

    def _spend(self, usd: Decimal) -> bool:
        """True: the money is used up, and the task waits for more."""
        self._snap = replace(self._snap, cost_usd=self._snap.cost_usd + usd)
        if self._snap.cost_usd < Decimal(self._snap.limits["usd"]):
            return False
        assert not self._steps, (
            f"the task waits for money, and the script still has {self._steps[0]!r}"
        )
        until = datetime.now(timezone.utc) + timedelta(days=7)
        self._snap = replace(self._snap, state="waiting", waits_for="money", wait_until=until)
        self._event("waits")
        return True

    def _no_more(self) -> None:
        assert not self._untaken, (
            f"the script of {self._declared.slug} ends on a result not taken: {self._untaken}"
        )
        assert self._last, f"the script of {self._declared.slug} ends without gives that Jay takes"
        output, lines = self._last
        self._end("not_met", unfinished={"output": output, "lines": (*lines, *self._unread)})

    def _skill(self, name: str) -> None:
        """A skill's body once: asked for again, it stands above and no event is written."""
        if name in self._skills:
            self._turn("jay", "You have read it: it stands above.", "skill")
            return
        self._skills.add(name)
        skills = self._declared.definition()["skills"]
        self._turn("jay", next(one["body"] for one in skills if one["name"] == name), "skill")
        self._event("called", f"skill:{name}")

    def _judge(self, output: object) -> list[Line]:
        """The lines of `done_when` that the second reading, as the script says it, did not pass."""
        lines: list[str] = self._declared.definition().get("done_when", [])
        if not lines:
            return []
        if len(json.dumps(output, ensure_ascii=False, default=str)) + self._heard > JUDGED_CHARS:
            verdicts: tuple[str, ...] = ("not_read",)
            if self._steps and self._steps[0].what == "judges":
                assert self._steps.pop(0).given == verdicts, (
                    "the result is too long to be read (over 64,000 characters with what was "
                    "said): write judges('not_read') after this gives, or none"
                )
        else:
            assert self._steps and self._steps[0].what == "judges", (
                f"{self._declared.slug} has done_when: write judges(...) after this gives"
            )
            verdicts = self._steps.pop(0).given
        if verdicts == ("not_read",):
            missed = [f"Not read: {line}" for line in lines]
            outcome, told = "cant_tell", missed
        else:
            missed = [one for one, v in zip(lines, verdicts, strict=True) if v != "holds"]
            outcome = "not_held" if "not" in verdicts else "cant_tell" if missed else "held"
            told = [
                one if v == "not" else f"cannot tell: {one}"
                for one, v in zip(lines, verdicts, strict=True)
                if v != "holds"
            ]
        self._event("called", "done_when", outcome)
        if told:
            self._turn("jay", "\n".join(f"done_when: {one}" for one in told))
        why = [v for v in verdicts if v != "holds"]
        if verdicts == ("not_read",):
            why *= len(missed)
        words = {"not": "not_held", "cannot_tell": "cant_tell", "not_read": "not_read"}
        return [Line(None, "done_when", one, words[v]) for one, v in zip(missed, why, strict=True)]

    def _uses(self, *abilities: str) -> str:
        used = [one["name"] for one in self._declared.definition()["abilities"]]
        mine = [one for one in abilities if one in used]
        assert mine, f"the script uses {abilities[0]}, which {self._declared.slug} does not use"
        return mine[0]

    def _call(self, step: Step) -> None:
        """An `ask_first` function asks before it runs."""
        assert step.function is not None
        name = step.function.name  # by its name: a reloaded file's function is the same one
        mine = {one.name: one for one in self._declared.tools}
        assert name in mine, (
            f"the script calls {name}, and {self._declared.slug} has "
            f"{', '.join(mine) or 'no function'}"
        )
        tool = mine[name]
        step = replace(step, function=tool)
        arguments = {k: v for k, v in step.given.items() if k not in tool.rows}
        try:
            tool.check(arguments)
        except Wrong as wrong:
            raise AssertionError(f"the script's call of {tool.name}: {wrong}") from None
        if tool.name not in self._declared.definition()["ask_first"]:
            self._run_call(step)
            return
        said = question(tool.definition()["description"], every_value(tool, step.given))
        if said is None:
            why = "its arguments are over 1,000 characters: nobody is asked"
            self._note(step, False, None)
            self._refused = True
            self._turn("jay", why, tool.name)
            return
        self._held = step
        self._wait_for("call", said, (YES, NO))

    def _run_call(self, step: Step) -> None:
        tool = step.function
        assert tool is not None
        who = "function"
        try:
            said = self._fake_call(tool, step.given)
        except Wrong as wrong:  # it cannot be copied for the hooks
            who, said = "jay", f"arguments: {wrong}"
        except ToolError as refused:  # words the agent would act on
            who, said = "jay", refused.words
        except AssertionError:  # the test's own word, which must fail it
            raise
        except Exception as failure:  # as `serve` has it: the class and line, in the log
            _say(logging.ERROR, "jay: call trial %s: %s", tool.name, where(failure))
            who, said = "jay", "the tool failed"
        self._note(step, who == "function", said)
        self._turn(who, said, tool.name)
        self._event("called", tool.name)

    def _note(self, step: Step, ok: bool, result: object) -> None:
        """A call as a check will be told of it."""
        tool = step.function
        assert tool is not None
        arguments = {k: copy.deepcopy(v) for k, v in step.given.items() if k not in tool.rows}
        made = {"tool": tool.name, "arguments": arguments, "ok": ok}
        self._made.append({**made, "result": result if ok else None})

    def _fake_call(self, tool: Tool[..., Any], arguments: dict[str, Any]) -> object:
        """As `serve` runs an agent's call, the agent's hooks and all."""
        rows = {name: arguments[name] for name in tool.rows if name in arguments}
        rows_given(list(rows.values()))
        sent = {name: value for name, value in arguments.items() if name not in tool.rows}
        hooks, loaded = dict(self._declared._hooks), tool.load(sent)
        used = own_copy(tool.name, loaded) if hooks else {}
        try:
            before_call(hooks, tool.name, used)
        except AssertionError as failure:  # the hook's own holds the call, as in `serve`
            _say(logging.ERROR, "jay: call trial %s: %s", tool.name, where(failure))
            raise ToolError("the tool failed") from None
        context = ToolContext(str(uuid.uuid4()), None, "test", "a-person")
        run = partial(tool.call, sent, rows, context, given=loaded)
        return run_call("trial", tool.name, hooks, tool.name, used, run)

    def _ask(self, words: str, why: str, to: str | None) -> None:
        self._uses("ask_person")
        assert why.strip() and len(why) <= MAX_QUESTION, (
            "Jay takes a `why` of 1,000 characters at most, and asks nobody without one"
        )
        declared = self._declared.definition()
        roles = [one["role"] for one in declared["abilities"] if "role" in one]
        role = to.removeprefix("role:") if to else roles[0] if len(roles) == 1 else None
        assert role in roles, f'say whom it asks: asks(..., to="role:..."), of {", ".join(roles)}'
        most = declared["limits"]["questions"]
        self._asked.append({"to": role, "answered": False})
        assert len(self._asked) <= most, f"Jay lets this agent ask {most} question(s) in a task"
        self._turn("model", words)
        self._event("called", "jay:ask_person")
        self._wait_for("question", words, (), why)

    def _wait_for(
        self, about: str, words: str, choices: tuple[str, ...], why: str | None = None
    ) -> None:
        until = datetime.now(timezone.utc) + timedelta(days=self._snap.limits["wait_days"])
        asked = Question(str(uuid.uuid4()), about, words, choices, until, why)
        self._ids.add(asked.id)
        self._snap = replace(
            self._snap, state="waiting", waits_for="person", wait_until=until, question=asked
        )
        self._event("waits")

    def _answered(self, words: str) -> None:
        assert self._snap.question
        if self._snap.question.about == "question":
            self._asked[-1]["answered"] = True
            # Jay's words for an answer; a yes or no before a call is not among them
            self._heard += len(f"Asked: {self._snap.question.text} Answered: {words}")
        self._answers[self._snap.question.id] = words
        self._turn("person", words)
        self._snap = replace(
            self._snap, state="working", waits_for=None, wait_until=None, question=None
        )
        self._event("answered")
        held, self._held = self._held, None
        if held and words == YES:
            self._run_call(held)
        elif held and held.function:
            self._note(held, False, None)
            self._refused = True
            self._turn("jay", "the person did not allow it", held.function.name)
        self._shut()

    def _give(self, result: object) -> None:
        agent = self._declared
        lines: list[Line] = []
        output: Any = result
        ruled: Exception | None = None  # the class's own rule: Jay knows the shape alone
        try:
            if not isinstance(result, dict):
                output = agent._output.dump(result)
            agent._output.load(output)
        except Wrong as wrong:
            came = f", {wrong.came} came" if wrong.came else ""
            lines = [Line(wrong.path or "output", None, wrong.wanted + came, "shape")]
            output = as_held(output)
        except Exception as failure:
            ruled = failure  # `output` says it, unless a check must be run
        self._untaken = untaken(output)
        if self._untaken:  # no round: the agent is told, and gives again
            self._refused = True
            self._sent_back = f". The last one was not taken: {self._untaken}"
            self._turn("model", "gives its result")
            self._turn("jay", f"The result is not taken: {self._untaken}")
            return
        broken = None
        if not lines:
            lines, broken = judged(agent, output, self._read, self._made, self._asked, ruled)
        self._turn("model", "gives its result")
        if broken:
            self._end("failed", broken, reason="check_broke", check=broken)
            return
        self._unread, self._sent_back = (), ""
        if lines:
            told = "\n".join(f"{one.check or one.field}: {one.says}" for one in lines)
            self._turn("jay", told)
            self._sent_back = f". The last one was sent back:\n{told}"
            # never read against its lines: a program is told so where the task ends like this
            done_when = self._declared.definition().get("done_when", ())
            self._unread = tuple(
                Line(None, "done_when", f"Not read: {one}", "not_read") for one in done_when
            )
        else:
            lines = self._judge(output)
        if not lines:
            self._end("done", output=output)
            return
        self._last = (output, tuple(lines))
        self._back += 1
        if self._back > ROUNDS:
            self._no_more()

    # What `AgentRun` asks of Jay.

    def _refresh(self, cut: Cut, until: float = 0.0) -> None:
        self._look_on()

    def _batch(
        self, after: int, cut: Cut, until: float = math.inf
    ) -> tuple[list[Event], int, bool]:
        self._look_on()
        new = [one for one in self._log if one.n > after]
        if not new and self.state not in _ENDED and until != math.inf:
            raise _late(f"the task {self.id} waits for {self.waits_for}", self.id)
        if not new:
            self._must_end()
        return new, len(self._log), self.state in _ENDED

    def _wait(self, timeout: float | None, cut: Cut) -> None:
        self._look_on()
        if self.state not in _ENDED and timeout is not None:
            raise _late(f"the task {self.id} waits for {self.waits_for}", self.id)
        self._must_end()

    def _must_end(self) -> None:
        money = "money, which no test gives: look at run.state and run.waits_for"
        answer = (
            "an answer that the script does not give and the program did not: give it with "
            "run.answer, or leave the loop at `waits`, where Jay's would wait too"
        )
        why = money if self.waits_for == "money" else answer
        assert self.state in _ENDED, f"the task waits for {why}"

    def _transcript(self, cut: Cut) -> list[Turn]:
        return list(self._turns)

    def _stop(self, cut: Cut) -> None:
        if self.state not in _ENDED:
            self._steps = []
            self._end("stopped")

    def _answer(self, question: Question | str, said: str | bool, cut: Cut) -> bool:
        ident = question.id if isinstance(question, Question) else question
        if isinstance(said, bool):  # as the client: the question itself, or one that waits
            waits = self.question if self.question and self.question.id == ident else None
            asked = question if isinstance(question, Question) else waits
            if not (asked and asked.about == "call" and asked.choices):
                raise _bad("words_or_choice", _YES_OR_NO)
            said = asked.choices[0 if said else 1]
        if not (self.question and self.question.id == ident):
            if ident not in self._ids:
                why = "the task has no such question for this program"
                raise Refused(why, "question_unknown", status=404)
            return self._answers.get(ident) == said
        choices = self.question.choices
        if choices and said not in choices:
            raise Refused(f"one of the choices: {', '.join(choices)}", "not_a_choice", status=422)
        if not choices:
            words_taken(said, MAX_ANSWER, "an answer")
        self._answered(said)
        if self._later:
            self._due = True
        else:
            self._play()
        return True
