"""`Agent` and `Limits`: what is declared and what is refused."""

import runpy
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from agents import Small, made_agent

from jay_sdk import Agent, JayError, Limits, TryAgain, tool
from jay_sdk.abilities import ask_person, data

FROM_ELSEWHERE = """
from dataclasses import dataclass
from pathlib import Path

from jay_sdk import Agent


@dataclass
class Plan:
    n: int


for told in (Path("instructions.md"), Path(__file__).parent / "instructions.md"):
    made = Agent("planner", description="Plans.", instructions=told, output=Plan)
    print(made.definition()["instructions"])
"""


def test_instructions_are_found_beside_the_file_that_makes_the_agent(tmp_path: Path) -> None:
    folder, elsewhere = tmp_path / "agent", tmp_path / "elsewhere"
    folder.mkdir()
    elsewhere.mkdir()
    (folder / "instructions.md").write_text("Café stock first.", "utf-8")
    (elsewhere / "instructions.md").write_text("the wrong one", "utf-8")
    (folder / "agent.py").write_text(FROM_ELSEWHERE, "utf-8")
    said = subprocess.run(
        [sys.executable, "-X", "utf8", str(folder / "agent.py")],
        cwd=elsewhere,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert said.stdout.split("\n")[:2] == ["Café stock first."] * 2


@pytest.mark.parametrize(
    "written, code",
    [(None, "words_missing"), (b"SECRET-ORDER \xff", "shape_refused")],
    ids=["no such file", "not UTF-8"],
)
def test_instructions_that_cannot_be_read(tmp_path: Path, written: bytes | None, code: str) -> None:
    path = tmp_path / "instructions.md"
    if written is not None:
        path.write_bytes(written)
    with pytest.raises(JayError) as error:
        made_agent(instructions=path)
    assert error.value.code == code
    assert "planner.instructions" in str(error.value)
    assert "SECRET" not in str(error.value)
    assert error.value.__suppress_context__


def test_the_least_of_a_limit() -> None:
    least = Limits(steps=1, hours=1, usd="0.01", questions=1, wait_days=1)
    assert made_agent(limits=least).definition()["limits"]["usd"] == "0.01"


@pytest.mark.parametrize("usd", [3, Decimal("3"), "3"])
def test_a_sum_leaves_as_decimal_text(usd: Any) -> None:
    assert made_agent(limits=Limits(usd=usd)).definition()["limits"]["usd"] == "3"


def test_a_share_of_a_sum_leaves_as_jay_keeps_it() -> None:
    """A third of a dollar has 28 digits, which Jay takes for no sum: four places, never upward."""
    for usd, sent in ((Decimal(1) / 3, "0.3333"), (Decimal(2) / 3, "0.6666"), ("0.50", "0.5")):
        assert made_agent(limits=Limits(usd=usd)).definition()["limits"]["usd"] == sent


@pytest.mark.parametrize(
    "said, code, most",
    [
        ({"steps": 201}, "limit_refused", "200"),
        ({"steps": 0}, "limit_refused", "200"),
        ({"hours": 9}, "limit_refused", "8"),
        ({"hours": 1.5}, "limit_refused", "8"),
        ({"usd": 21}, "limit_refused", "20"),
        ({"usd": "0"}, "limit_refused", "20"),
        ({"usd": "0.009"}, "limit_refused", "0.01"),
        ({"usd": "NaN"}, "limit_refused", "20"),
        ({"usd": "a lot"}, "shape_refused", "usd"),
        ({"usd": True}, "shape_refused", "usd"),
        ({"questions": 11}, "limit_refused", "10"),
        ({"wait_days": 31}, "limit_refused", "30"),
    ],
)
def test_a_limit_out_of_reach_names_what_may_be_said(
    said: dict[str, Any], code: str, most: str
) -> None:
    with pytest.raises(JayError) as error:
        Limits(**said)
    assert error.value.code == code
    assert most in str(error.value)


@tool(effect="read", returns=())
def capacity(line: str) -> str:
    """Hours."""
    return line


@pytest.mark.parametrize(
    "more, code, field",
    [
        ({"tools": [capacity], "ask_first": ["capacity"]}, "function_unknown", "ask_first"),
        ({"tools": [data], "ask_first": [data]}, "function_unknown", "ask_first"),
        ({"tools": [ask_person("maintenance-lead")]}, "name_refused", "abilities"),
        ({"tools": ["web"]}, "ability_unknown", "abilities"),
        ({"tools": [ask_person(f"role:r{n}") for n in range(6)]}, "too_large", "abilities"),
        ({"kinds": "salary"}, "unknown_kind", "kinds"),
        ({"description": "x" * 401}, "too_long", "description"),
    ],
)
def test_what_else_is_refused(more: dict[str, Any], code: str, field: str) -> None:
    with pytest.raises(JayError) as error:
        made_agent(**more)
    assert error.value.code == code
    assert f"planner.{field}" in str(error.value)


@pytest.mark.parametrize("slug", ["Planner", "a_b", "-a", "a" * 39, ""])
def test_a_slug_that_is_none(slug: str) -> None:
    with pytest.raises(JayError) as error:
        Agent(slug, description="Plans.", instructions="Plan.", output=Small)
    assert error.value.code == "name_refused"


def test_a_function_that_is_no_tool() -> None:
    with pytest.raises(TypeError, match="@tool"):
        made_agent(tools=[len])


def test_the_same_ability_twice_is_one() -> None:
    abilities = made_agent(tools=[data, data]).definition()["abilities"]
    assert abilities == [{"name": "data"}]


def test_nothing_of_an_agents_words_is_in_its_repr() -> None:
    planner = made_agent(instructions="SECRET-ORDER", description="SECRET-WORDS")
    assert repr(planner) == "Agent('planner')"
    assert "SECRET" not in repr(TryAgain("SECRET-VALUE"))


MADE = """
from dataclasses import dataclass
from pathlib import Path

from jay_sdk import Agent


@dataclass
class Plan:
    n: int


class Own(Agent[Plan]):
    pass


said = dict(description="Plans.", instructions=Path("instructions.md"), output=Plan)
made = {
    "typed": Agent[Plan]("planner", **said),
    "subclass": Own("planner", **said),
}
"""


HELPER = """
from pathlib import Path

from jay_sdk import Agent


class Ours(Agent):
    def __init__(self, output):
        super().__init__(
            "planner",
            description="Plans.",
            instructions=Path("instructions.md"),
            output=output,
        )


def planner(output):
    return Agent("planner", description="P.", instructions=Path("instructions.md"), output=output)
"""


def _folder(tmp_path: Path, name: str, instructions: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "instructions.md").write_text(instructions, "utf-8")
    return folder


@pytest.mark.parametrize("how", ["typed", "subclass"])
def test_the_file_that_writes_the_agent_is_the_one_that_counts(tmp_path: Path, how: str) -> None:
    folder = _folder(tmp_path, "agent", "Mine.")
    (folder / "agent.py").write_text(MADE, "utf-8")
    made = runpy.run_path(str(folder / "agent.py"))["made"]
    assert made[how].definition()["instructions"] == "Mine."


def test_through_a_developers_helper_the_helpers_folder_counts(tmp_path: Path) -> None:
    folder = _folder(tmp_path, "shared", "The helper's.")
    (folder / "helper.py").write_text(HELPER, "utf-8")
    helper = runpy.run_path(str(folder / "helper.py"))
    for made in (helper["planner"](Small), helper["Ours"](Small)):
        assert made.definition()["instructions"] == "The helper's."


def test_a_byte_order_mark_is_no_part_of_the_instructions(tmp_path: Path) -> None:
    path = tmp_path / "instructions.md"
    path.write_bytes(b"\xef\xbb\xbfPlan.")
    assert made_agent(instructions=path).definition()["instructions"] == "Plan."
    path.write_bytes(b"\xef\xbb\xbf")
    with pytest.raises(JayError, match="has none") as error:
        made_agent(instructions=path)
    assert error.value.code == "words_missing"


@pytest.mark.parametrize("told", ["instructions.md", "  docs/Plan.TXT\n"])
def test_a_files_name_given_as_the_words_is_refused(told: str) -> None:
    with pytest.raises(JayError, match=r"Path\(") as error:
        made_agent(instructions=told)
    assert error.value.code == "words_missing"
    assert told.strip() not in str(error.value)


def test_words_of_more_than_one_line_may_end_in_a_files_name() -> None:
    told = "Plan.\nThe rules are in rules.md"
    assert made_agent(instructions=told).definition()["instructions"] == told


@pytest.mark.parametrize(
    "more, field",
    [
        ({"description": None}, "description"),
        ({"instructions": None}, "instructions"),
        ({"tools": data}, "tools"),
        ({"tools": capacity}, "tools"),
        ({"tools": [capacity], "ask_first": capacity}, "ask_first"),
        ({"ask_first": data}, "ask_first"),
        ({"tools": [ask_person(5)]}, "abilities"),  # type: ignore[arg-type]
    ],
)
def test_a_wrong_kind_of_thing_is_refused_in_words(more: dict[str, Any], field: str) -> None:
    with pytest.raises(JayError) as error:
        made_agent(**more)
    assert f"planner.{field}" in str(error.value)


@pytest.mark.parametrize(
    "said, words",
    [
        ({"steps": 201}, "1 to 200, 40 where left out"),
        ({"usd": 21}, "from 0.01 to 20, 2 where left out; a task that reaches it waits"),
        ({"usd": 1.5}, "never a float, which cannot hold a sum of money exactly"),
    ],
)
def test_a_limits_error_says_the_reach_and_the_default(said: dict[str, Any], words: str) -> None:
    with pytest.raises(JayError, match=words):
        Limits(**said)
