"""`jay.query`: checked rows from a query the company approved."""

import logging
import os
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from paired import pair
from pydantic_like import Order as PydanticLike
from roof import Roof, page, param, project, query
from server import READ, Reply, refusal

import jay_sdk
from jay_sdk import Jay, JayError, _keys, _session

LIST, TOKEN, LEAVE = "GET /sdk/v1/queries", "POST /sdk/v1/token", "POST /sdk/v1/leave"


def program(roof: Roof, code: str = "Jay().query('open_orders')") -> str:
    """Another process of this machine."""
    done = subprocess.run(
        [sys.executable, "-c", f"from jay_sdk import Jay\n{code}"],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.stderr


def test_the_token_is_got_kept_in_memory_and_renewed_before_it_ends(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = laptop.stub
    Jay().query("open_orders")
    Jay().query("open_orders")  # one process: one token, one copy
    assert len(stub.of(TOKEN)) == 1
    copy = stub.of(TOKEN)[0].body["copy"]
    later = time.monotonic() + 560
    monkeypatch.setattr(_session, "_now", lambda: later)
    Jay().query("open_orders")
    assert [call.body["copy"] for call in stub.of(TOKEN)] == [copy, copy]
    _session._leave()
    assert laptop.left == [copy]
    assert stub.of(LEAVE)[0].headers["authorization"] == f"Bearer {laptop.issued[-1]}"


def test_a_process_leaves_its_place_at_its_end(laptop: Roof) -> None:
    assert program(laptop) == ""
    assert len(laptop.left) == 1


def test_a_leave_that_fails_is_not_said(laptop: Roof) -> None:
    laptop.instead["leave"] = [refusal(500, "internal_error")]
    assert program(laptop) == ""


def test_a_forked_child_takes_a_copy_of_its_own(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    Jay().query("open_orders")
    pid = os.getpid()
    monkeypatch.setattr(os, "getpid", lambda: pid + 1)
    Jay().query("open_orders")
    first, second = (call.body["copy"] for call in laptop.stub.of(TOKEN))
    assert first != second


def test_two_programs_of_one_laptop_run_side_by_side(laptop: Roof) -> None:
    Jay().query("open_orders")
    assert program(laptop) == ""
    first, second = (call.body["copy"] for call in laptop.stub.of(TOKEN))
    assert first != second


def test_a_servers_second_copy_is_told_which_pairing_is_held(roof: Roof) -> None:
    pair(roof, "build-box", "server", action="run", environment="test")
    Jay().query("open_orders")  # this process holds the place until its end
    said = program(roof)
    assert "Busy" in said and "build-box" in said and "40 seconds" in said


def test_which_pairing_it_takes(roof: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(JayError, match="not paired"):
        Jay().query("open_orders")
    first = pair(roof, "one")
    Jay().query("open_orders")
    second = pair(roof, "two")
    with pytest.raises(JayError, match=r"JAY_MACHINE.*one, two"):
        Jay().query("open_orders")
    Jay(machine="two").query("open_orders")
    monkeypatch.setenv("JAY_MACHINE", "one")
    Jay().query("open_orders")
    used = [roof.tokens[t]["id"] for t in roof.issued]
    assert used == [first["id"], second["id"]]
    with pytest.raises(JayError, match="three"):
        Jay(machine="three").query("open_orders")


def test_a_report_key_alone_reads_nothing(roof: Roof) -> None:
    with pytest.raises(JayError, match="jay login"):
        Jay(report_key="jrp_a_bbbbbbbbbbbb").query("open_orders")


@pytest.mark.parametrize("strict", [False, True])
def test_work_without_a_report_key_does_not_begin(laptop: Roof, strict: bool) -> None:
    jay = Jay(strict=strict)  # the pairing is for reading
    said = "made in Jay.*JAY_REPORT_KEY"
    with pytest.raises(ValueError, match=said) as caught, jay.track("finance__night"):
        pytest.fail("the body ran")
    assert "pair" not in str(caught.value)
    assert laptop.stub.calls == []
    assert jay.query("open_orders").rows()


def test_project_goes_with_each_call_and_two_projects_ask_which(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch
) -> None:
    Jay(project="billing").query("open_orders")
    monkeypatch.setenv("JAY_PROJECT", "stock")
    Jay().queries()
    sent = [c.headers.get("jay-project") for c in laptop.stub.calls if c.kind in (LIST, READ)]
    assert sent == ["billing", "billing", "stock"]
    body = {"code": "which_project", "message": "no", "projects": [project(), project("stock")]}
    laptop.instead["queries"] = [Reply(409, body)]
    with pytest.raises(jay_sdk.WhichProject, match=r"(?s)billing.*stock") as caught:
        Jay().queries()
    assert caught.value.projects == (project()["id"], project("stock")["id"])
    assert "Acme" in str(caught.value)
    with pytest.raises(ValueError, match="JAY_PROJECT"):
        Jay(project="a\r\nX: 1")


def test_a_date_a_decimal_and_a_whole_number_go_as_the_door_reads_them(laptop: Roof) -> None:
    kinds = [("day", "date"), ("least", "decimal"), ("top", "integer"), ("who", "text")]
    laptop.listed = [query(params=[param(*kind) for kind in kinds])]
    jay = Jay()
    jay.query(
        "open_orders", day=date(2026, 12, 31), least=Decimal("1E+2"), params={"top": 5}, who="a"
    )
    assert laptop.stub.of(READ)[-1].body["params"] == {
        "day": "2026-12-31",
        "least": "100",
        "top": 5,
        "who": "a",
    }
    good: dict[str, Any] = {"day": "2026-12-31", "least": "1", "top": 5, "who": "a"}
    before = len(laptop.stub.of(READ))
    for name, value in [
        ("least", 1234.5),
        ("day", datetime(2026, 1, 1, 7)),
        ("top", True),
        ("who", None),
        ("least", Decimal("NaN")),
    ]:
        with pytest.raises(jay_sdk.InvalidArguments) as caught:
            jay.query("open_orders", **{**good, name: value})
        assert caught.value.parameter == name
        assert "1234.5" not in str(caught.value)
    for values, name in [({"day": "x"}, "least"), ({**good, "nope": 1}, "nope")]:
        with pytest.raises(jay_sdk.InvalidArguments, match=name):
            jay.query("open_orders", **values)
    with pytest.raises(jay_sdk.InvalidArguments, match="top"):
        jay.query("open_orders", params=good, top=1)  # given twice
    assert len(laptop.stub.of(READ)) == before


def test_a_parameter_the_kept_list_does_not_know_is_looked_up_again(laptop: Roof) -> None:
    jay = Jay()
    jay.query("open_orders")
    laptop.listed = [query(version=2, params=[param("top", "integer")])]
    jay.query("open_orders", top=1)
    assert len(laptop.stub.of(LIST)) == 2


def test_a_parameter_called_system_goes_through_params(laptop: Roof) -> None:
    names = [param("system", "text"), param("key", "text"), param("params", "text")]
    laptop.listed = [query(params=names)]
    Jay().query("open_orders", system="erp", key="k", params={"system": "s", "params": "p"})
    sent = laptop.stub.of(READ)[0].body
    assert sent["system"] == "erp"
    assert sent["params"] == {"system": "s", "key": "k", "params": "p"}


def test_the_next_page_is_followed_when_there_is_one(laptop: Roof) -> None:
    laptop.pages = [page(next="p2"), page([["A-2", "1", None]], whole=False, why_part="rows")]
    result = Jay().query("open_orders")
    assert [row["number"] for row in result.rows(part=True)] == ["A-1", "A-2"]
    assert (result.whole, result.why_part) == (False, "rows")
    assert [c.body.get("after") for c in laptop.stub.of(READ)] == [None, "p2"]
    laptop.pages = [page(next="same")]
    with pytest.raises(JayError, match="page"):
        Jay().query("open_orders")


def test_the_first_sample_of_a_process_is_said_once_in_the_log(
    laptop: Roof, caplog: pytest.LogCaptureFixture
) -> None:
    jay = Jay()
    jay.query("open_orders")
    assert "sample" not in caplog.text
    laptop.pages = [page(sample=True)]
    assert jay.query("open_orders").sample and Jay().query("open_orders").sample
    said = [r for r in caplog.records if "sample" in r.getMessage()]
    assert [(r.name, r.levelno) for r in said] == [("jay_sdk", logging.WARNING)]


@pytest.mark.parametrize("why", ["rows", "values", "size", "masked"])
def test_rows_of_a_result_that_is_not_whole_raise_and_part_says_yes(laptop: Roof, why: str) -> None:
    laptop.pages = [page(whole=False, why_part=why)]
    result = Jay().query("open_orders")
    with pytest.raises(jay_sdk.NotWhole, match=why) as caught:
        result.rows()
    assert caught.value.why == why
    assert len(result.rows(part=True)) == 1


def test_a_cut_or_masked_value_stays_as_it_came_in_a_part(laptop: Roof) -> None:
    laptop.pages = [page([["A-1", "***", "2026-1"]], whole=False, why_part="masked")]
    [row] = Jay().query("open_orders").rows(part=True)
    assert (row["total"], row["due"]) == ("***", "2026-1")


@dataclass
class Order:
    number: str
    total: Decimal


def test_rows_into_a_dataclass_and_into_a_pydantic_class(laptop: Roof) -> None:
    result = Jay().query("open_orders")
    assert result.rows(Order) == [Order("A-1", Decimal("10.50"))]  # a new column harms nothing
    [made] = result.rows(PydanticLike)
    assert made.data["total"] == Decimal("10.50") and made.data["number"] == "A-1"


@dataclass
class Picky:
    number: str

    def __post_init__(self) -> None:
        raise ValueError(f"bad {self.number}")


@dataclass
class Wants:
    missing: str


@pytest.mark.parametrize("kind", [Picky, Wants])
def test_a_row_that_does_not_fit_is_in_no_error(laptop: Roof, kind: type) -> None:
    result = Jay().query("open_orders")
    with pytest.raises(JayError, match=f"(?s){kind.__name__}.*number") as caught:
        result.rows(kind)
    assert "A-1" not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__context__ is None


def test_money_is_decimal_a_float_stays_a_float_and_a_date_a_date(laptop: Roof) -> None:
    kinds = ["decimal", "integer", "float", "date", "datetime", "time", "boolean", None, "string"]
    values = ["1.10", "7", 2, "2026-01-02", "2026-01-02T03:04:05", "03:04:00", True, "01", None]
    columns = [{"name": f"c{at}", "type": kind, "kind": "text"} for at, kind in enumerate(kinds)]
    laptop.pages = [page([values], columns=columns)]
    result = Jay().query("open_orders")
    got = list(result.rows()[0].values())
    assert [type(value).__name__ for value in got] == [
        "Decimal", "int", "float", "date", "datetime", "time", "bool", "str", "NoneType"
    ]  # fmt: skip
    assert got[4].tzinfo is None  # a source's time has no zone
    assert result.read_at == datetime(2026, 12, 25, 1, tzinfo=timezone.utc)
    assert (result.version, result.columns[0]) == (1, columns[0])


def test_money_of_no_known_type_is_still_a_decimal(laptop: Roof) -> None:
    kinds = {"number": "text", "total": "money", "due": "text"}
    laptop.pages = [page(columns=[{"name": n, "type": None, "kind": k} for n, k in kinds.items()])]
    [row] = Jay().query("open_orders").rows()
    assert (row["total"], row["due"]) == (Decimal("10.50"), "2026-12-31")


def test_a_value_that_is_not_of_its_type_is_not_passed_on_nor_named(laptop: Roof) -> None:
    laptop.pages = [page([["A-1", "1", "secret-12"]])]
    with pytest.raises(JayError, match=r"row 1.*due") as caught:
        Jay().query("open_orders").rows()
    assert "secret-12" not in "".join(traceback.format_exception(caught.value))


def test_the_list_says_what_there_is(laptop: Roof) -> None:
    [found] = Jay().queries()
    assert (found.key, found.system, found.name["en"]) == ("open_orders", "erp", "Open orders")
    laptop.listed, laptop.reading = [], "closed"
    closed = Jay().queries()
    assert closed == [] and closed.reading == "closed" and "owner" in repr(closed)


def test_an_answer_that_is_none_of_jays_is_an_error(laptop: Roof) -> None:
    for body in ({}, {"rows": "no"}):
        laptop.instead["read"] = [Reply(200, body)]
        with pytest.raises(JayError) as caught:
            Jay().query("open_orders")
        assert caught.value.code == "bad_answer"


def test_an_answer_over_the_reports_limit_is_read(laptop: Roof) -> None:
    laptop.pages = [page([["x" * 200, "1", None]] * 500)]
    assert len(Jay().query("open_orders").rows()) == 500


def test_no_secret_and_no_row_in_an_error_or_a_repr(
    laptop: Roof, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    laptop.listed = [query(params=[param("who", "text")])]
    jay, value = Jay(), "VALUE-9"  # not in a line of source a traceback shows
    result = jay.query("open_orders", who=value)
    texts = [repr(jay), repr(result), str(result), repr(jay.queries()), repr(_session._SESSIONS)]
    texts += [repr(s) for s in _session._SESSIONS.values()]
    laptop.instead["read"] = [refusal(500, "internal_error")]
    with pytest.raises(JayError) as caught:
        jay.query("open_orders", who=value)
    texts += [str(caught.value), repr(caught.value), str(vars(caught.value)), caplog.text]
    texts += ["".join(traceback.format_exception(caught.value))]
    said = "".join(texts)
    for secret in ["A-1", "10.50", "VALUE-9", "jmt_", *laptop.issued]:
        assert secret not in said


def test_a_page_seen_before_or_of_other_columns_ends_the_read(laptop: Roof) -> None:
    laptop.pages = [page(next="a"), page(next="b"), page(next="a"), page()]
    with pytest.raises(JayError, match="page"):
        Jay().query("open_orders")
    other = [{"name": n, "type": "string", "kind": "text"} for n in ("number", "due", "total")]
    laptop.pages = [page(next="a"), page(columns=other)]
    with pytest.raises(JayError, match="page"):
        Jay().query("open_orders")


def test_a_result_is_whole_when_each_of_its_pages_is(laptop: Roof) -> None:
    masked = page([["A-1", "***", None]], next="a", whole=False, why_part="masked")
    laptop.pages = [masked, page()]
    result = Jay().query("open_orders")
    assert (result.whole, result.why_part) == (False, "masked")
    with pytest.raises(jay_sdk.NotWhole, match="masked"):
        result.rows()
    assert len(result.rows(part=True)) == 2
    laptop.pages = [page(next="a"), page()]
    result = Jay().query("open_orders")
    assert (result.whole, result.why_part) == (True, None)


def test_the_list_handed_back_is_the_callers_own(laptop: Roof) -> None:
    laptop.listed = [query(params=[param("top", "integer")])]
    jay = Jay()
    jay.queries().clear()
    with pytest.raises(jay_sdk.InvalidArguments, match="top"):
        jay.query("open_orders")


@pytest.mark.parametrize("call", ["query", "queries"])
def test_what_goes_wrong_with_a_key_is_a_jay_error(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    def ask() -> object:
        return Jay().query("open_orders") if call == "query" else Jay().queries()

    for raised in (
        _keys.MissingExtra('the "cli" extra'),
        _keys.KeyFileError("the key file is not whole"),
        ValueError("a key that is no key"),
    ):

        def fail(*_: object, wrong: Exception = raised) -> str:
            raise wrong

        monkeypatch.setattr(_keys, "assertion", fail)
        with pytest.raises(JayError) as caught:
            ask()
        assert str(caught.value) == str(raised)
