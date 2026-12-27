"""What `serve` tells Jay it has: the tools the chat is offered, then the agents.

`contract/calls.json` and `contract/agent_runs.json` have the shapes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ._agent import Agent
from ._errors import Refused
from ._tool import Tool, _json
from ._track import _say


@dataclass
class Declared:
    """What Jay answered: a call is run only under a digest that stands here."""

    functions: dict[str, set[str]] = field(default_factory=dict)  # name -> digests
    agents: dict[str, Agent[Any]] = field(default_factory=dict)  # digest -> agent, for checks
    no_agents: bool = False  # said of a Jay that has no agents yet


def served(
    tools: Sequence[Tool[..., Any]], agents: Sequence[Agent[Any]]
) -> dict[str, Tool[..., Any]]:
    """What `serve` was given, checked: every function that may be run, by its name."""
    if (
        not (tools or agents)
        or not all(isinstance(one, Tool) for one in tools)
        or not all(isinstance(one, Agent) for one in agents)
    ):
        raise TypeError("serve takes functions made tools with @tool, and agents")
    if len({one.slug for one in agents}) != len(agents):
        raise ValueError("two agents have one slug")
    named = {one.name: one for one in tools}
    if len(named) != len(tools):
        raise ValueError("two tools have one name")
    for function in (function for agent in agents for function in agent.tools):
        if named.setdefault(function.name, function) is not function:
            raise ValueError("two tools have one name")
    return named


def version(agent: Agent[Any]) -> dict[str, Any]:
    """The declaration with its sets in one order, as Jay's digest has them."""
    made = agent.definition()
    made.pop("title", None)
    for function in made["functions"]:
        function["returns"] = sorted(function["returns"])
        function.pop("title", None)  # no part of Jay's digest
    for name in ("kinds", "abilities", "ask_first", "checks", "functions"):
        made[name] = sorted(made[name], key=_json)
    return made


def say_serving(tools: Sequence[Tool[..., Any]], agents: Sequence[Agent[Any]]) -> None:
    """A tool by the name people read in Jay, its own after it where that differs."""
    named = (t.title or t.name.replace("_", " ") for t in tools)
    shown = (n if n == t.name else f"{n} ({t.name})" for n, t in zip(named, tools, strict=True))
    served = [f"{a.title} ({a.slug})" if a.title else a.slug for a in agents]
    _say(
        logging.INFO,
        "jay: serving %s",
        ", ".join(dict.fromkeys([*shown, *served])),
    )


def declare(
    put: Callable[[str, dict[str, Any]], dict[str, Any]],
    tools: Sequence[Tool[..., Any]],
    agents: Sequence[Agent[Any]],
    before: Declared,
) -> Declared:
    said = Declared(no_agents=before.no_agents)
    states: list[tuple[str, str, str]] = []
    body = put("/sdk/v1/tools", {"tools": [one.definition() for one in tools]})
    try:
        answered = {one["name"]: (one["digest"], one["state"]) for one in body["tools"]}
        for tool in tools:
            digest, state = answered[tool.name]
            said.functions[tool.name] = {digest}
            states.append(("tool", tool.name, state))
    except (KeyError, TypeError):
        raise _unusable() from None
    # both are always said, the empty list too: so Jay hears of what is served no more
    try:
        body = put("/sdk/v1/agents", {"agents": [one.definition() for one in agents]})
    except Refused as no:
        if agents or (no.status, no.code) != (404, "not_found"):
            raise
        if not said.no_agents:  # an older Jay: the empty list it has no door for says nothing
            _say(logging.WARNING, "jay: this Jay has no agents yet")
            said.no_agents = True
        body = {"agents": []}
    try:
        by_slug = {one["slug"]: one for one in body["agents"]}
        for agent in agents:
            one = by_slug[agent.slug]
            said.agents[one["digest"]] = agent
            states.append(("agent", agent.slug, one["state"]))
            digests = {of["name"]: of["digest"] for of in one["functions"]}
            for tool in agent.tools:
                said.functions.setdefault(tool.name, set()).add(digests[tool.name])
    except (KeyError, TypeError):
        raise _unusable() from None
    say_serving(tools, agents)
    for kind, name, state in states:
        if state != "approved":
            why = {
                "draft": "waits for the approval of the company's owner",
                "refused": "was refused by the company's owner: change it, or ask why",
                "withdrawn": "was taken back by the company's owner",
            }.get(state, "is not approved")
            _say(logging.WARNING, "jay: %s %s %s", kind, name, why)
    return said


def _unusable() -> Refused:
    return Refused("Jay's answer cannot be used", "bad_answer", status=200)
