"""An agent for the tests that declare one."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from jay_sdk import Agent, Worked


@dataclass
class Small:
    total: Worked[Decimal]


def made_agent(output: Any = Small, **more: Any) -> Agent[Any]:
    said: dict[str, Any] = {"description": "Plans.", "instructions": "Plan.", **more}
    return Agent("planner", output=output, **said)
