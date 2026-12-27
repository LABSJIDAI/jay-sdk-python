"""A tool has a name people read: `@tool(title=...)`."""

import logging
from dataclasses import dataclass
from typing import Any

import pytest

from jay_sdk import Agent, JayError, Tool, tool
from jay_sdk._access import refused
from jay_sdk._agent_shown import _dev_key
from jay_sdk._client import Answer
from jay_sdk._declare import version
from jay_sdk.testing import FakeJay


def line_status(line: str) -> int:
    """Current state of a production line."""
    return 1


def _made(title: Any = None) -> Tool[..., Any]:
    return tool(effect="read", returns=(), title=title)(line_status)


def test_a_title_is_sent_when_given_and_only_then() -> None:
    assert _made(" Hat durumu ").definition()["title"] == "Hat durumu"
    assert "title" not in _made().definition()
    assert len(_made("x" * 80).definition()["title"]) == 80


@pytest.mark.parametrize(
    "title, code",
    [
        ("", "words_missing"),
        ("   ", "words_missing"),
        ("!!!", "words_missing"),
        (5, "words_missing"),
        ("x" * 81, "too_long"),
        ("Line\nstatus", "words_refused"),
        ("Line\u2028status", "words_refused"),
        ("Line\u200bstatus", "words_refused"),
        ("Line\u3164status", "words_refused"),
        ("Line\tstatus", "words_refused"),
    ],
)
def test_a_title_jay_would_refuse_is_refused_here(title: Any, code: str) -> None:
    with pytest.raises(JayError, match="title") as caught:
        _made(title)
    assert caught.value.code == code


def test_a_changed_title_is_no_newversion() -> None:
    def agent(function: Tool[..., Any]) -> Agent[Any]:
        @dataclass
        class Plan:
            total: int

        return Agent("planner", description="P.", instructions="P.", output=Plan, tools=[function])

    one, other = agent(_made("Hat durumu")), agent(_made("Line status"))
    assert one.definition() != other.definition()  # it is sent
    assert version(one) == version(other)
    assert _dev_key("1", one, "Plan", 0) == _dev_key("1", other, "Plan", 0)


def test_serving_says_the_name_people_read(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, "jay_sdk")

    @tool(effect="read", returns=())
    def open_orders() -> int:
        """Orders."""
        return 1

    @tool(effect="read", returns=())
    def stops() -> int:
        """Stops."""
        return 1

    FakeJay().serve(tools=[_made("Hat durumu"), open_orders, stops])
    said = "jay: serving Hat durumu (line_status), open orders (open_orders), stops"
    assert said in caplog.messages


@pytest.mark.parametrize("code", ["words_missing", "words_refused"])
def test_a_title_jay_refuses_has_a_sentence_of_its_own(code: str) -> None:
    body = {"code": code, "message": "no", "field": "tools[0].title"}
    said = str(refused(Answer(422, body)))
    assert "title" in said and "Latin letter or a digit" in said and "give orders" in said
    assert "Latin" not in str(refused(Answer(422, {**body, "field": "tools[0].description"})))


def test_an_agents_title_is_sent_and_is_no_newversion() -> None:
    @dataclass
    class Plan:
        total: int

    def agent(**more: Any) -> Agent[Any]:
        return Agent("planner", description="P.", instructions="P.", output=Plan, **more)

    named, plain = agent(title=" Bak\u0131m plan\u0131 "), agent()
    assert named.definition()["title"] == "Bak\u0131m plan\u0131"
    assert "title" not in plain.definition()
    assert version(named) == version(plain)
    assert _dev_key("1", named, "t", 0) == _dev_key("1", plain, "t", 0)
