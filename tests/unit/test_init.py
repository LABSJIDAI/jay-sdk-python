"""`jay init --agent`, and what `jay dev` shows of a task."""

import io
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from jay_sdk import Agent, Worked
from jay_sdk._cli import main
from jay_sdk.testing import FakeJay, asks, gives


def _trial(folder: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [sys.executable, "-W", "error", "-m", "pytest", "-q", "-p", "no:cacheprovider", "trials"],
        cwd=folder,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def test_init_makes_a_folder_whose_trial_is_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--agent", "free-lines"]) == 0
    folder = tmp_path / "free-lines"
    made = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert made == [
        "agent.py",
        "instructions.md",
        "tools/__init__.py",
        "tools/lines.py",
        "trials/test_agent.py",
    ]
    assert "jay dev agent.py" in capsys.readouterr().out
    ran = _trial(folder)
    assert ran.returncode == 0, ran.stdout + ran.stderr


def test_init_writes_over_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    mine = tmp_path / "planner" / "trials" / "test_agent.py"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine", encoding="utf-8")
    assert main(["init", "--agent", "planner"]) == 2
    assert "trials" in capsys.readouterr().err
    assert (
        mine.read_text(encoding="utf-8") == "mine" and not (tmp_path / "planner/agent.py").exists()
    )


def test_init_takes_an_agents_name_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--agent", "../x"]) == 2
    assert list(tmp_path.iterdir()) == []


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@dataclass
class Plan:
    total: Worked[int]


def test_under_jay_dev_each_step_is_shown_and_the_developer_is_asked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JAY_DEV_PID", str(os.getpid()))
    monkeypatch.setattr(sys, "stdin", _Terminal("L1\n"))
    agent = Agent(
        "planner",
        description="Plans.",
        instructions="Plan.",
        tools=[__import__("jay_sdk.abilities").abilities.ask_person("role:lead")],
        output=Plan,
    )
    jay = FakeJay().script([asks("Which \x1b line?", why="It decides the plan."), gives(Plan(1))])
    run = jay.agents.run(agent, "Plan")
    assert run.output == Plan(1)
    assert next(run.events()).kind == "begun"  # the program still sees them all
    said = capsys.readouterr().err
    assert "step_begun" in said and "Which ? line?" in said and "\x1b" not in said
    assert said.count("jay dev: waits") == 1 and "ended" in said


def test_the_instructions_file_is_named_to_jay_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = tmp_path / "watch"
    (tmp_path / "how.md").write_text("Plan.", encoding="utf-8")
    monkeypatch.setenv("JAY_DEV_WATCH", str(watch))
    Agent("planner", description="Plans.", instructions=tmp_path / "how.md", output=Plan)
    stat = (tmp_path / "how.md").stat()
    line = f"{stat.st_mtime_ns} {stat.st_size} {tmp_path / 'how.md'}"
    assert watch.read_text(encoding="utf-8").splitlines() == [line]
