"""`@agent.check` and `TryAgain`: what a check may be."""

import functools
import logging
from collections.abc import Callable
from decimal import Decimal
from typing import Any, TypedDict

import pytest
from agents import Small, made_agent

from jay_sdk import JayError, TryAgain


def test_a_check_is_declared_by_its_name_and_first_paragraph() -> None:
    planner = made_agent()

    @planner.check
    def one_stop_a_day(plan: Small) -> None:
        """One stop a day, e.g. in the 1. vardiya
        of a line. No more.

        This is for whoever reads the code.
        """

    assert planner.definition()["checks"] == [
        {
            "name": "one_stop_a_day",
            "description": "One stop a day, e.g. in the 1. vardiya of a line. No more.",
        }
    ]
    one_stop_a_day(Small(Decimal(1)))  # still the developer's function


class Another(TypedDict):
    total: int


def no_words(plan: Small) -> None:
    pass


def two(plan: Small, other: Small) -> None:
    """Two."""


def none() -> None:
    """None."""


def bare(plan) -> None:  # type: ignore[no-untyped-def]
    """Bare."""


def other(plan: Another) -> None:
    """Another class."""


async def later(plan: Small) -> None:
    """Later."""


@pytest.mark.parametrize(
    "function, code",
    [
        (no_words, "words_missing"),
        (two, "shape_refused"),
        (none, "shape_refused"),
        (bare, "shape_refused"),
        (other, "shape_refused"),
        (later, "shape_refused"),
    ],
)
def test_a_check_that_cannot_be_one(function: Callable[..., Any], code: str) -> None:
    with pytest.raises(JayError) as error:
        made_agent().check(function)
    assert error.value.code == code


def test_two_checks_of_one_name_and_more_than_ten() -> None:
    def made(name: str) -> Callable[[Small], None]:
        def one(plan: Small) -> None:
            """Holds."""

        one.__name__ = name
        return one

    planner = made_agent()
    for n in range(10):
        planner.check(made(f"check_{n}"))
    for name, code in (("check_0", "name_taken"), ("check_10", "too_large")):
        with pytest.raises(JayError) as error:
            planner.check(made(name))
        assert error.value.code == code


def test_words_to_try_again_that_are_too_long_are_refused_in_a_trial(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert TryAgain("x" * 500).words == "x" * 500
    with caplog.at_level(logging.ERROR, "jay_sdk"), pytest.raises(ValueError, match="500"):
        TryAgain("SECRET" + "x" * 500)
    assert "500" in caplog.text and "SECRET" not in caplog.text
    with pytest.raises(ValueError):
        TryAgain(" ")


def returns_bool(plan: Small) -> bool:
    """Holds."""
    return True


async def _async(plan: Small) -> None:
    """Holds."""


@functools.wraps(_async)
def behind_a_wrapper(*args: Any) -> None:
    _async(*args)  # type: ignore[unused-coroutine]


@pytest.mark.parametrize(
    "function, words",
    [(returns_bool, "returns nothing"), (behind_a_wrapper, "plain function")],
)
def test_a_check_that_would_never_say_no(function: Callable[..., Any], words: str) -> None:
    function.__name__ = "holds"
    with pytest.raises(JayError, match=words) as error:
        made_agent().check(function)
    assert error.value.code == "shape_refused"


def test_an_annotation_that_cannot_be_resolved_is_said_as_that() -> None:
    def holds(plan: "NotThere") -> None:  # type: ignore[name-defined]  # noqa: F821
        """Holds."""

    with pytest.raises(JayError, match="cannot be resolved"):
        made_agent().check(holds)


@pytest.mark.parametrize(
    "written",
    [
        'def holds(plan: "logging.Nope") -> None:',
        "def holds(plan: Nowhere) -> None:",  # no `from __future__`: 3.14 reads it late
        "def holds(plan: Small) -> \"Small | 'x'\":",
    ],
)
def test_any_failure_to_read_a_checks_annotations_names_the_agent_and_the_check(
    written: str,
) -> None:
    names: dict[str, Any] = {"logging": logging, "Small": Small, "__name__": "written"}
    try:
        exec(compile(f'{written}\n    """Holds."""', "written", "exec", dont_inherit=True), names)
    except NameError:
        pytest.skip("before 3.14 such a function cannot even be written")
    with pytest.raises(JayError, match=r"planner\.checks: holds.*cannot be resolved") as error:
        made_agent().check(names["holds"])
    assert error.value.code == "shape_refused"
