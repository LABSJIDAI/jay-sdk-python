"""`jay init --agent NAME`: a folder with an agent, its instructions, a function and a trial."""

from __future__ import annotations

from pathlib import Path

from ._access import Usage
from ._agent import SLUG
from ._tool import MAX_NAME

_AGENT = '''"""The agent. With no Jay: `python -m pytest trials`. With Jay: `jay dev agent.py`."""

from dataclasses import dataclass
from pathlib import Path

from jay_sdk import Agent, Jay, TryAgain, Worked
from jay_sdk.abilities import ask_person

from tools.lines import hours


@dataclass
class Plan:
    line: str
    free_hours: Worked[int]  # worked out by the agent, and shown as that


agent = Agent(
    "@NAME@",
    description="Says which line has the most free hours.",  # what the owner reads first
    instructions=Path("instructions.md"),
    tools=[hours, ask_person("role:maintenance-lead")],
    output=Plan,
)


@agent.check
def a_line_with_room(plan: Plan) -> None:
    """The line named has free hours."""
    if plan.free_hours <= 0:
        raise TryAgain("That line has no free hours; name another")


if __name__ == "__main__":
    run = Jay().agents.run(agent, "Which line has the most free hours?")
    print(run.output)
'''

_INSTRUCTIONS = """Look at the hours of the lines L1 and L2 and name the one with the most free.
If they are equal, ask the maintenance lead which to take.
"""

_TOOL = '''from jay_sdk import tool

FREE = {"L1": 8, "L2": 3}  # your own database or system stands here


@tool(effect="read", returns=())
def hours(line: str) -> int:
    """Free hours of a line this week.

    :param line: the line, such as L1
    """
    return FREE.get(line, 0)
'''

_TRIAL = '''"""A task played with no network: your function and check really run."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from jay_sdk.testing import FakeJay, calls, gives

from agent import Plan, agent
from tools.lines import hours


def test_the_line_with_room_is_named() -> None:
    jay = FakeJay().script([calls(hours, line="L1"), gives(Plan("L1", 8))])
    run = jay.agents.run(agent, "Which line has the most free hours?")
    assert run.output == Plan("L1", 8)
'''

_FILES = {
    "agent.py": _AGENT,
    "instructions.md": _INSTRUCTIONS,
    "tools/__init__.py": "",
    "tools/lines.py": _TOOL,
    "trials/test_agent.py": _TRIAL,
}


def agent(name: str) -> int:
    if not (len(name) <= MAX_NAME and SLUG.fullmatch(name)):
        raise Usage(f"an agent's name is {SLUG.pattern}, {MAX_NAME} characters at most")
    folder = Path(name)
    if there := [path for path in _FILES if (folder / path).exists()]:
        raise Usage(f"nothing was written: {name} already has {', '.join(there)}")
    for path, words in _FILES.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        with open(folder / path, "x", encoding="utf-8") as out:  # never over a file
            out.write(words.replace("@NAME@", name))
    print(f"Made {name}/. In it: `python -m pytest trials`, then `jay dev agent.py`.")
    return 0
