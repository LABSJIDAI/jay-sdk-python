"""What the rows of a read become: money, columns, a developer's own class."""

from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from roof import Roof, page
from server import Reply

from jay_sdk import Jay, JayError


@pytest.mark.parametrize("kind", ["float", "decimal", "integer", "string", None])
def test_money_is_a_decimal_whatever_its_type_says(laptop: Roof, kind: str | None) -> None:
    columns = [
        {"name": "total", "type": kind, "kind": "money"},
        {"name": "weight", "type": "float", "kind": "quantity"},
    ]
    given = [0.1, "12.50", 7, "n/a", "NaN", None]
    for sample in (False, True):
        laptop.pages = [page([[value, 0.1] for value in given], columns=columns, sample=sample)]
        rows = Jay().query("open_orders").rows()
        assert [row["total"] for row in rows] == [
            Decimal("0.1"),
            Decimal("12.50"),
            Decimal("7"),
            "n/a",
            "NaN",
            None,
        ]
        assert [type(row["total"]) for row in rows[:3]] == [Decimal] * 3
        assert type(rows[0]["weight"]) is float


def test_money_is_known_from_the_answer_alone(laptop: Roof) -> None:
    laptop.listed = []  # the list knows nothing of the query
    assert Jay().query("open_orders").rows()[0]["total"] == Decimal("10.50")
    assert len(laptop.stub.of("GET /sdk/v1/queries")) == 1


def test_a_column_of_no_kind_is_no_answer_of_jays(laptop: Roof) -> None:
    columns = [{"name": "total", "type": "decimal"}]
    laptop.instead["read"] = [Reply(200, page([["1"]], columns=columns))]
    with pytest.raises(JayError) as caught:
        Jay().query("open_orders")
    assert caught.value.code == "bad_answer"


def test_two_columns_of_one_name_are_refused(laptop: Roof) -> None:
    columns = [{"name": "total", "type": "decimal", "kind": "money"}] * 2
    laptop.pages = [page([["1", "2"]], columns=columns)]
    with pytest.raises(JayError, match="total") as caught:
        Jay().query("open_orders")
    assert caught.value.code == "bad_answer"


@dataclass
class Defaulted:
    number: str
    amount: Decimal = Decimal(0)  # no column of this name
    seen: int = field(default=0, init=False)


@dataclass
class OwnField:
    number: str
    seen: int = field(default=0, init=False)


def test_a_dataclass_field_no_column_matches_does_not_keep_its_default(laptop: Roof) -> None:
    result = Jay().query("open_orders")
    with pytest.raises(JayError, match=r"Defaulted.*amount.*total") as caught:
        result.rows(Defaulted)
    assert caught.value.code == "row_does_not_fit" and "seen" not in str(caught.value)
    assert result.rows(OwnField) == [OwnField("A-1")]
    laptop.pages = [page([])]
    assert Jay().query("open_orders").rows(Defaulted) == []  # nothing to sum
