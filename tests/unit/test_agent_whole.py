"""What more an agent is given: a level of model, lines of when it is finished, skills,
conversations, Jay's abilities and the company's own hooks."""

import copy
import functools
import logging
import threading
import time
import typing
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cli import until
from serving import Serving, serving

from jay_sdk import Agent, JayError, ToolError, Worked, abilities, tool


@dataclass
class Plan:
    line: str
    total: Worked[Decimal]


ran: list[dict[str, Any]] = []


@tool(effect="read", returns=())
def capacity(line: str) -> int:
    """Hours of a line."""
    ran.append({"line": line})
    if line == "broken":
        raise KeyError("SECRET-ERROR")
    return 8


def _agent(slug: str = "planner", **more: Any) -> Agent[Plan]:
    said: dict[str, Any] = {"tools": [capacity], **more}
    return Agent(slug, description="Plans.", instructions="Plan.", output=Plan, **said)


def _skill(folder: Path, name: str, text: str) -> Path:
    (folder / name).mkdir(parents=True, exist_ok=True)
    path = folder / name / "SKILL.md"
    path.write_text(text, "utf-8")
    return path


def _simple(name: str, body: str = "Do it so.") -> str:
    return f"---\nname: {name}\ndescription: How.\n---\n\n{body}\n"


# declaring

NEW = ("model", "effort", "done_when", "hooks", "skills", "conversations")


def test_the_definition_leaves_out_what_is_empty() -> None:
    plain = _agent(model="standard", effort=None, done_when=[], conversations=False).definition()
    assert not set(NEW) & set(plain)
    said = _agent(model="fast", effort="low", done_when=["B.", " A. "], conversations=True)
    made = said.definition()
    assert {k: made[k] for k in NEW if k in made} == {
        "model": "fast",
        "effort": "low",
        "done_when": ["B.", "A."],
        "conversations": True,
    }


def test_hooks_and_skills_are_said_by_name_in_one_order(tmp_path: Path) -> None:
    _skill(tmp_path, "1", _simple("zeta"))
    _skill(tmp_path, "2", _simple("alpha"))
    planner = _agent(skills=tmp_path)

    @planner.on_error
    def told(name: str, arguments: Mapping[str, Any], error: BaseException) -> None:
        pass

    @planner.after_tool
    def seen(name: str, arguments: Mapping[str, Any], result: object) -> None:
        pass

    made = planner.definition()
    assert made["hooks"] == ["after_tool", "on_error"]
    assert [one["name"] for one in made["skills"]] == ["alpha", "zeta"]


def test_jays_abilities_are_named_without_a_role() -> None:
    names = ["forecast", "explain", "production", "reports", "cash", "margin", "stock"]
    made = _agent(tools=[getattr(abilities, name) for name in names]).definition()
    assert made["abilities"] == [{"name": name} for name in names]


@pytest.mark.parametrize(
    ("more", "code", "field"),
    [
        ({"done_when": "Every stop."}, "shape_refused", "done_when"),
        ({"done_when": [3]}, "shape_refused", "done_when"),
        ({"done_when": ["Two\nlines."]}, "words_refused", "done_when"),
        ({"model": None}, "shape_refused", "model"),
        ({"conversations": 1}, "shape_refused", "conversations"),
        ({"skills": 3}, "shape_refused", "skills"),
        ({"skills": "no-such-folder"}, "words_missing", "skills"),
    ],
)
def test_what_else_is_refused(more: dict[str, Any], code: str, field: str) -> None:
    with pytest.raises(JayError) as error:
        _agent(**more)
    assert error.value.code == code
    assert f"planner.{field}" in str(error.value)


def _one(name: str, arguments: Mapping[str, Any]) -> None:
    pass


async def _async(name: str, arguments: Mapping[str, Any]) -> None:
    pass


def _yields(name: str, arguments: Mapping[str, Any]) -> Iterator[None]:
    yield None


@pytest.mark.parametrize("hook", [_async, _yields, lambda name: None, 3])
def test_a_hook_that_could_not_hold_a_call_is_refused(hook: Any) -> None:
    with pytest.raises(JayError) as error:
        _agent().before_tool(hook)
    assert error.value.code == "shape_refused"
    assert "planner.hooks" in str(error.value)


def test_one_hook_of_each() -> None:
    planner = _agent()
    assert planner.before_tool(_one) is _one
    with pytest.raises(JayError):
        planner.before_tool(_one)


# skills


def test_a_path_of_skills_is_read_beside_the_calling_file(tmp_path: Path) -> None:
    _skill(tmp_path / "skills", "day", _simple("choosing-the-day"))
    scope = {"__file__": str(tmp_path / "agent.py"), "Agent": Agent, "Plan": Plan}
    made = "Agent('planner', description='P.', instructions='P.', output=Plan, skills='skills')"
    exec(f"planner = {made}", scope)
    assert scope["planner"].definition()["skills"] == [  # type: ignore[attr-defined]
        {"name": "choosing-the-day", "description": "How.", "body": "Do it so."}
    ]


@pytest.mark.parametrize(
    ("head", "description"),
    [
        ('description: "A: \\"quoted\\" one."', 'A: "quoted" one.'),
        ("description: 'The line''s day.'", "The line's day."),
        ("# a comment\n\ndescription: Plain, as it is.", "Plain, as it is."),
        ("license: MIT\nmetadata:\n  author: someone\ndescription: How.", "How."),
    ],
)
def test_the_front_matter(tmp_path: Path, head: str, description: str) -> None:
    text = f"\ufeff---\r\nname: day\r\n{head}\r\n---\r\n# Title\r\n\r\n---\r\n\tSo \u26a0\ufe0f\r\n"
    (tmp_path / "day").mkdir()
    (tmp_path / "day" / "SKILL.md").write_bytes(text.encode())
    (made,) = _agent(skills=tmp_path).definition()["skills"]
    body = "# Title\n\n---\n\tSo \u26a0\ufe0f"
    assert made == {"name": "day", "description": description, "body": body}


@pytest.mark.parametrize(
    ("text", "line", "code"),
    [
        ("name: day\n", 1, "shape_refused"),
        ("---\nname: day\ndescription: How.\n", 4, "shape_refused"),
        ("---\nname: day\ndescription: >\n  How.\n---\nBody\n", 3, "shape_refused"),
        ("---\nname: day\ndescription:\n  How.\n---\nBody\n", 4, "shape_refused"),
        ("---\nname: day\njust words\n---\nBody\n", 3, "shape_refused"),
        ("---\nname: day\nname: night\n---\nBody\n", 3, "shape_refused"),
        ('---\nname: day\ndescription: "How.\n---\nBody\n', 3, "shape_refused"),
        ("---\nname: day\ndescription: How.\n---\nA\nB\u202e\n", 6, "words_refused"),
    ],
)
def test_what_cannot_be_read_is_named_by_file_and_line(
    tmp_path: Path, text: str, line: int, code: str
) -> None:
    path = _skill(tmp_path, "day", text)
    with pytest.raises(JayError) as error:
        _agent(skills=tmp_path)
    assert error.value.code == code
    assert f"{path}, line {line}:" in str(error.value)
    assert "How." not in str(error.value)


def test_bytes_that_are_no_text(tmp_path: Path) -> None:
    (tmp_path / "day").mkdir()
    (tmp_path / "day" / "SKILL.md").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(JayError) as error:
        _agent(skills=tmp_path)
    assert error.value.code == "shape_refused"


def test_other_files_are_said_not_to_be_sent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _skill(tmp_path, "day", _simple("day", body="SECRET-BODY"))
    (tmp_path / "day" / "plan.py").write_text("x", "utf-8")
    (tmp_path / "notes.md").write_text("x", "utf-8")
    (tmp_path / "empty").mkdir()
    (tmp_path / ".DS_Store").write_text("x", "utf-8")
    assert len(_agent(skills=tmp_path).definition()["skills"]) == 1
    for name in ("plan.py", "notes.md", "empty"):
        assert name in caplog.text
    assert ".DS_Store" not in caplog.text and "SECRET-BODY" not in caplog.text


def test_a_folder_with_no_skill_is_refused(tmp_path: Path) -> None:
    with pytest.raises(JayError) as error:
        _agent(skills=tmp_path)
    assert error.value.code == "words_missing"


def test_a_skill_is_read_once(tmp_path: Path) -> None:
    path = _skill(tmp_path, "day", _simple("day"))
    first = _agent(skills=tmp_path)
    path.write_text(_simple("day", body="Otherwise."), "utf-8")
    assert first.definition()["skills"][0]["body"] == "Do it so."
    assert _agent(skills=tmp_path).definition() == first.definition()


# hooks, as `serve` runs them


@pytest.fixture(autouse=True)
def _nothing_ran() -> None:
    ran.clear()


def _end(
    jay_side: Serving,
    agent: str | None,
    line: str = "L1",
    name: str = "capacity",
    arguments: dict[str, Any] | None = None,
    version: str | None = "",
    **more: Any,
) -> dict[str, Any]:
    """One call of a function, as the agent of this slug made it, and how it ended. `version`:
    another than the one this program declared; None: the call says none.
    """
    if agent and version == "":
        until(lambda: agent in jay_side.agent_digests)
        version = jay_side.agent_digests[agent]
    until(lambda: name in jay_side.digests)
    before = len(jay_side.ends)
    given = {"line": line} if arguments is None else arguments
    digest = jay_side.digests[name]
    jay_side.queue(name, given, digest=digest, agent=agent, agent_digest=version, **more)
    until(lambda: len(jay_side.ends) > before)
    end = dict(jay_side.ends[-1][1])
    del end["claim_id"]
    return end


def _looked(planner: Agent[Plan], seen: list[Any]) -> None:
    @planner.before_tool
    def look(name: str, arguments: Mapping[str, Any]) -> None:
        seen.append((planner.slug, "before", name, dict(arguments)))

    @planner.after_tool
    def after(name: str, arguments: Mapping[str, Any], result: object) -> None:
        seen.append((planner.slug, "after", name, result))

    @planner.on_error
    def told(name: str, arguments: Mapping[str, Any], error: BaseException) -> None:
        seen.append((planner.slug, "error", name, type(error)))


def test_the_hooks_of_the_agent_that_called_run(jay_side: Serving) -> None:
    seen: list[Any] = []
    hooked, plain = _agent("hooked"), _agent("plain")
    _looked(hooked, seen)
    with serving(jay_side, [], agents=[hooked, plain]):
        done = {"outcome": "done", "result": 8}
        assert _end(jay_side, "plain") == done
        assert seen == []
        assert _end(jay_side, "hooked") == done
        assert seen == [
            ("hooked", "before", "capacity", {"line": "L1"}),
            ("hooked", "after", "capacity", 8),
        ]
        seen.clear()
        assert _end(jay_side, "hooked", "broken") == {"outcome": "failed"}
        assert seen[1:] == [("hooked", "error", "capacity", KeyError)]
        ran.clear()
        seen.clear()
        # a version this machine does not serve, and a call that says no agent where only agents
        # have the function: neither is run past the hooks
        assert _end(jay_side, "hooked", version="0" * 64) == {"outcome": "not_run"}
        here = jay_side.agent_digests["hooked"]  # and a name that is not that version's
        assert _end(jay_side, "stranger", version=here) == {"outcome": "not_run"}
        assert _end(jay_side, None) == {"outcome": "not_run"}
        assert seen == [] and ran == []


def test_each_agents_call_runs_its_own_hooks_alone(jay_side: Serving) -> None:
    seen: list[Any] = []
    one, other = _agent("one"), _agent("other")
    _looked(one, seen)
    _looked(other, seen)
    with serving(jay_side, [capacity], agents=[one, other]):
        for slug in ("other", "one"):
            assert _end(jay_side, slug) == {"outcome": "done", "result": 8}
            assert {who for who, *_ in seen} == {slug}
            seen.clear()


@pytest.mark.parametrize("hook", ["before_tool", "after_tool", "on_error"])
def test_a_call_that_names_an_agent_and_no_version_never_passes_its_hooks(
    jay_side: Serving, hook: str
) -> None:
    hooked = _agent("hooked", tools=[capacity])
    getattr(hooked, hook)(lambda *given: None)
    with serving(jay_side, [capacity, kept], agents=[hooked]):
        assert _end(jay_side, "hooked", version=None) == {"outcome": "not_run"}
        assert ran == []
        where: dict[str, Any] = {"where": {}}  # no hooks on it: an older Jay is served as before
        end = _end(jay_side, "hooked", name="kept", arguments=where, version=None)
        assert end["outcome"] == "done"


def test_the_chats_own_call_has_no_hooks(jay_side: Serving) -> None:
    seen: list[Any] = []
    hooked = _agent("hooked")
    _looked(hooked, seen)
    with serving(jay_side, [capacity], agents=[hooked]):
        assert _end(jay_side, None) == {"outcome": "done", "result": 8}
        assert seen == []


@pytest.mark.parametrize(
    ("fault", "end"),
    [
        (ToolError("Not on a Friday"), {"outcome": "failed", "error": "Not on a Friday"}),
        (KeyError("SECRET-HOOK"), {"outcome": "failed"}),
        (False, {"outcome": "failed"}),  # an answer is no yes
    ],
)
def test_a_hook_that_raises_holds_the_call(
    jay_side: Serving, caplog: pytest.LogCaptureFixture, fault: Any, end: dict[str, Any]
) -> None:
    planner = _agent()
    errors: list[BaseException] = []

    @planner.before_tool
    def look(name: str, arguments: Mapping[str, Any]) -> None:
        if isinstance(fault, BaseException):
            raise fault
        return fault  # type: ignore[no-any-return]

    @planner.on_error
    def told(name: str, arguments: Mapping[str, Any], error: BaseException) -> None:
        errors.append(error)  # a refusal is no error of the function

    with serving(jay_side, [], agents=[planner]):
        assert _end(jay_side, "planner") == end
        assert ran == [] and errors == []
        assert "SECRET-HOOK" not in caplog.text


def test_what_after_and_on_error_raise_changes_nothing(
    jay_side: Serving, caplog: pytest.LogCaptureFixture
) -> None:
    planner = _agent()

    @planner.after_tool
    def after(name: str, arguments: Mapping[str, Any], result: object) -> None:
        raise ToolError("SECRET-AFTER")

    @planner.on_error
    def told(name: str, arguments: Mapping[str, Any], error: BaseException) -> None:
        raise ToolError("SECRET-TOLD")

    with serving(jay_side, [], agents=[planner]):
        with caplog.at_level(logging.ERROR, "jay_sdk"):
            assert _end(jay_side, "planner") == {"outcome": "done", "result": 8}
            assert _end(jay_side, "planner", "broken") == {"outcome": "failed"}
        assert "after_tool" in caplog.text and "on_error" in caplog.text
        assert "SECRET" not in caplog.text


def test_a_hook_changes_no_value(jay_side: Serving) -> None:
    planner = _agent()

    @planner.before_tool
    def look(name: str, arguments: Any) -> None:
        arguments["line"] = "L9"

    with serving(jay_side, [], agents=[planner]):
        assert _end(jay_side, "planner")["outcome"] == "done"
        assert ran == [{"line": "L1"}]


def test_a_hook_that_answers_too_late_is_no_yes(jay_side: Serving) -> None:
    planner = _agent()
    release, back = threading.Event(), threading.Event()

    @planner.before_tool
    def look(name: str, arguments: Mapping[str, Any]) -> None:
        release.wait(20)
        back.set()

    with serving(jay_side, [], agents=[planner]):
        assert _end(jay_side, "planner", seconds=1) == {"outcome": "timed_out"}
        release.set()
        assert back.wait(5)
        time.sleep(0.2)
        assert ran == []


def test_a_line_of_done_when_is_one_line() -> None:
    assert _agent(done_when=["A.\n", "A."]).definition()["done_when"] == ["A.", "A."]
    with pytest.raises(JayError, match="line 2 has a line break: one line each") as error:
        _agent(done_when=["A.", "B.\r\nC."])
    assert error.value.code == "words_refused"


# what the function will use


@dataclass
class Where:
    plant: str = "all"


@tool(effect="read", returns=())
def stock(plant: str = "all", weeks: list[str] = ["mon"], unit: str | None = "kg") -> list[str]:  # noqa: B006
    """Stock of a plant."""
    ran.append({"plant": plant, "weeks": list(weeks), "unit": unit})
    if plant == "broken":
        raise ToolError("No such plant")
    return [plant]


@tool(effect="read", returns=())
def kept(where: Where) -> str:
    """Where it is kept."""
    ran.append({"plant": where.plant})
    return where.plant


@pytest.mark.parametrize(
    ("given", "used"),
    [
        ({}, {"plant": "all", "weeks": ["mon"], "unit": "kg"}),
        ({"unit": None, "plant": "P1"}, {"plant": "P1", "weeks": ["mon"], "unit": None}),
        ({"plant": "broken"}, {"plant": "broken", "weeks": ["mon"], "unit": "kg"}),
    ],
)
def test_a_hook_sees_what_the_function_will_use(
    jay_side: Serving, given: dict[str, Any], used: dict[str, Any]
) -> None:
    planner = _agent(tools=[stock])
    seen: list[Any] = []

    def look(arguments: Any) -> None:
        seen.append(copy.deepcopy(dict(arguments)))
        arguments["weeks"].append("tue")  # a copy, the default too
        arguments["plant"] = "other"

    planner.before_tool(lambda name, arguments: look(arguments))
    planner.after_tool(lambda name, arguments, result: look(arguments))
    planner.on_error(lambda name, arguments, error: look(arguments))
    with serving(jay_side, [], agents=[planner]):
        _end(jay_side, "planner", name="stock", arguments=given)
        _end(jay_side, "planner", name="stock", arguments=given)
    assert seen == [used] * 4
    assert ran == [used] * 2


def test_a_hook_sees_the_defaults_of_an_arguments_parts(jay_side: Serving) -> None:
    planner = _agent(tools=[kept])
    seen: list[Any] = []
    planner.before_tool(lambda name, arguments: seen.append(arguments))
    with serving(jay_side, [], agents=[planner]):
        _end(jay_side, "planner", name="kept", arguments={"where": {}})
    assert seen == [{"where": Where()}]


@pytest.mark.parametrize("hook", ["after_tool", "on_error"])
def test_a_slow_hook_takes_no_end_away(jay_side: Serving, hook: str) -> None:
    planner = _agent()
    release = threading.Event()
    getattr(planner, hook)(lambda name, arguments, given: release.wait(20) and None)
    with serving(jay_side, [], agents=[planner]):
        line, end = ("L1", {"outcome": "done", "result": 8})
        if hook == "on_error":
            line, end = "broken", {"outcome": "failed"}
        try:
            assert _end(jay_side, "planner", line, seconds=2) == end
        finally:
            release.set()


def test_what_a_hook_edits_changes_nothing_jay_receives(jay_side: Serving) -> None:
    planner = _agent(tools=[stock])

    def after(name: str, arguments: Any, result: Any) -> None:
        result.append("SECRET")

    def told(name: str, arguments: Any, error: Any) -> None:
        error.words = "SECRET"

    planner.after_tool(after)
    planner.on_error(told)
    with serving(jay_side, [], agents=[planner]):
        done = _end(jay_side, "planner", name="stock", arguments={"plant": "P1"})
        assert done == {"outcome": "done", "result": ["P1"]}
        failed = _end(jay_side, "planner", name="stock", arguments={"plant": "broken"})
        assert failed == {"outcome": "failed", "error": "No such plant"}


class _Later:
    async def __call__(self, name: str, arguments: Mapping[str, Any]) -> None:
        pass


@pytest.mark.parametrize("kind", ["before_tool", "after_tool", "on_error"])
def test_an_object_that_answers_later_is_no_hook(kind: str) -> None:
    async def three(one: object, name: str, arguments: object, more: object) -> None:
        pass

    later: Any = _Later() if kind == "before_tool" else type("L", (), {"__call__": three})()
    for hook in (later, functools.partial(_async) if kind == "before_tool" else later):
        with pytest.raises(JayError) as error:
            getattr(_agent(), kind)(hook)
        assert error.value.code == "shape_refused"


@pytest.mark.parametrize("empty", ["", "  ", ".", Path("")])
def test_an_empty_path_of_skills_is_refused(empty: Any) -> None:
    with pytest.raises(JayError, match="name the folder") as error:
        _agent(skills=empty)
    assert error.value.code == "words_missing"


def test_only_a_file_named_exactly_skill_md_is_a_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _skill(tmp_path, "day", _simple("day"))
    (tmp_path / "night").mkdir()
    (tmp_path / "night" / "skill.md").write_text(_simple("night"), "utf-8")
    real = Path.is_file

    def as_on_a_mac(path: Path) -> bool:
        return real(path) or real(path.with_name(path.name.lower()))

    monkeypatch.setattr(Path, "is_file", as_on_a_mac)
    assert [one["name"] for one in _agent(skills=tmp_path).definition()["skills"]] == ["day"]
    assert "skill.md is not sent" in caplog.text


@pytest.mark.parametrize("what", ["folder", "file"])
def test_a_link_that_leads_out_of_the_folder_is_refused(tmp_path: Path, what: str) -> None:
    outside = _skill(tmp_path / "elsewhere", "day", _simple("day", body="SECRET-BODY"))
    skills = tmp_path / "skills"
    skills.mkdir()
    if what == "folder":
        link = skills / "day"
        link.symlink_to(outside.parent, target_is_directory=True)
    else:
        (skills / "day").mkdir()
        link = skills / "day" / "SKILL.md"
        link.symlink_to(outside)
    with pytest.raises(JayError) as error:
        _agent(skills=skills)
    assert error.value.code == "shape_refused"
    assert str(link) in str(error.value) and "SECRET" not in str(error.value)


def test_the_eleventh_skill_is_refused(tmp_path: Path) -> None:
    for number in range(11):
        _skill(tmp_path, str(number), _simple(f"skill-{number}"))
    with pytest.raises(JayError) as error:
        _agent(skills=tmp_path)
    assert error.value.code == "too_large"


def test_lengths_are_measured_as_jay_measures_them(tmp_path: Path) -> None:
    def apart(count: int) -> str:
        return "e\u0301" * count  # `é` written as two code points

    _skill(tmp_path, "day", f"---\nname: day\ndescription: {apart(400)}\n---\n{apart(11000)}\n")
    agent = Agent(
        "planner",
        description=apart(400),
        instructions="Plan.",
        output=Plan,
        done_when=[apart(200)],
        skills=tmp_path,
    )

    def holds(plan: Plan) -> None:
        pass

    holds.__doc__ = apart(400)
    agent.check(holds)

    def lines() -> str:
        return ""

    lines.__doc__ = apart(400)
    assert tool(effect="read", returns=())(lines).definition()["name"] == "lines"
    with pytest.raises(JayError):
        _agent(done_when=[apart(201)])


@pytest.mark.parametrize("head", ["description: Stop # not Fridays", "description: # later"])
def test_a_hash_another_reader_takes_as_a_comment_is_refused(tmp_path: Path, head: str) -> None:
    path = _skill(tmp_path, "day", f"---\nname: day\n{head}\n---\nBody\n")
    with pytest.raises(JayError) as error:
        _agent(skills=tmp_path)
    assert error.value.code == "shape_refused" and f"{path}, line 3:" in str(error.value)


def test_the_skills_total_is_measured_after_nfc(tmp_path: Path) -> None:
    for number in range(5):  # 150,000 bytes as written, 100,000 as Jay counts them
        _skill(tmp_path, str(number), _simple(f"skill-{number}", body="s\u0327" * 10000))
    assert len(_agent(skills=tmp_path).definition()["skills"]) == 5


@pytest.mark.parametrize("hook", ["after_tool", "on_error"])
def test_a_stop_waits_for_a_running_hook(jay_side: Serving, hook: str) -> None:
    planner = _agent()
    release, told = threading.Event(), threading.Event()

    def slow(name: str, arguments: object, given: object) -> None:
        release.wait(20)
        told.set()

    getattr(planner, hook)(slow)
    with serving(jay_side, [], agents=[planner]) as (jay, thread, _):
        _end(jay_side, "planner", "L1" if hook == "after_tool" else "broken")
        jay.stop()
        try:
            thread.join(1)
            assert thread.is_alive() and not told.is_set()
        finally:
            release.set()
        thread.join(10)
        assert not thread.is_alive() and told.is_set()


class Falsy(Exception):
    """An error that says of itself that it is none."""

    def __len__(self) -> int:
        return 0


@pytest.mark.parametrize("agent", [None, "planner"], ids=["the chat", "an agent"])
def test_an_error_is_an_error_whatever_its_class_says_of_itself(
    jay_side: Serving, agent: str | None
) -> None:
    @tool(effect="read", returns=())
    def falsy() -> str:
        """Fails."""
        raise Falsy

    planner = _agent(tools=[falsy])
    told: list[BaseException] = []
    planner.on_error(lambda name, arguments, error: told.append(error))
    with serving(jay_side, [falsy], agents=[planner]):
        assert _end(jay_side, agent, name="falsy", arguments={}) == {"outcome": "failed"}
    assert [type(error) for error in told] == ([Falsy] if agent else [])


@dataclass
class Registers:
    """A value whose copying registers a hook: between the call's copy and `before_tool`."""

    line: str = "L1"

    def __deepcopy__(self, memo: dict[int, Any]) -> "Registers":
        for agent in self.late:
            agent.before_tool(self.refuse)
        self.late.clear()
        return Registers(self.line)

    late: typing.ClassVar[list[Agent[Any]]] = []

    @staticmethod
    def refuse(name: str, arguments: Mapping[str, Any]) -> None:
        raise ToolError("Held")


@tool(effect="read", returns=())
def registered(one: Registers) -> str:
    """Registers."""
    return "ok"


def test_one_call_has_one_set_of_hooks(jay_side: Serving) -> None:
    planner = _agent(tools=[registered])
    planner.after_tool(lambda name, arguments, result: None)
    Registers.late.append(planner)
    sent: dict[str, Any] = {"one": {}}
    with serving(jay_side, [], agents=[planner]):
        first = _end(jay_side, "planner", name="registered", arguments=sent)
        assert first == {"outcome": "done", "result": "ok"}
        then = _end(jay_side, "planner", name="registered", arguments=sent)
        assert then == {"outcome": "failed", "error": "Held"}
