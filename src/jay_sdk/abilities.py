"""What of Jay's an agent may use, beside the company's own functions: `tools=[data, ...]`."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "Ability",
    "ask_person",
    "cash",
    "data",
    "explain",
    "forecast",
    "margin",
    "production",
    "queries",
    "reports",
    "stock",
]


@dataclass(frozen=True)
class Ability:
    """One of Jay's own abilities. `Agent` refuses one that Jay does not have."""

    name: str
    role: str | None = None


data = Ability("data")  # a question in words, for which Jay writes and checks the read
queries = Ability("queries")  # the queries the company approved, by the model's own choice


# Jay's finished work, where the company has it on
forecast = Ability("forecast")
explain = Ability("explain")  # why a figure moved
production = Ability("production")
reports = Ability("reports")
cash = Ability("cash")
margin = Ability("margin")
stock = Ability("stock")


def ask_person(role: str) -> Ability:
    """A question to the person the owner puts in a role: `ask_person("role:maintenance-lead")`.
    The code names the role, never the person.
    """
    return Ability("ask_person", role)
