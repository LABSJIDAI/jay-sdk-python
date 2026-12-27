"""`jay.query` when Jay is away or says no."""

import asyncio
import time
from collections.abc import Callable
from typing import Any

import pytest
from paired import pair
from roof import Roof, page, query
from server import READ, Reply, refusal

import jay_sdk
from jay_sdk import AsyncJay, Jay, JayError, Stopped, _client, _query
from jay_sdk._client import Answer, call

TOKEN = "POST /sdk/v1/token"


@pytest.mark.parametrize(
    "first",
    [
        [Reply(502, b"<html>")],
        [Reply(503, {"code": "unavailable", "message": "no"}, {"Retry-After": "0"})],
        [Reply(502, b""), Reply(503, b""), Reply(502, b"")],
    ],
)
def test_a_restart_of_jay_is_waited_out(laptop: Roof, first: list[Reply]) -> None:
    laptop.instead["read"] = list(first)
    assert Jay().query("open_orders").rows()
    assert len(laptop.stub.of(READ)) == len(first) + 1


def test_a_dropped_line_is_asked_again(laptop: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    dropped = [True]

    def once(url: str, **asked: Any) -> Any:
        if url.endswith("/read") and dropped:
            dropped.pop()
            return Answer(why="RemoteDisconnected")
        return call(url, **asked)

    monkeypatch.setattr(_client, "call", once)
    assert Jay().query("open_orders").rows()


def test_a_token_jay_no_longer_knows_is_got_again(laptop: Roof) -> None:
    jay = Jay()
    jay.query("open_orders")
    laptop.tokens.clear()
    assert jay.query("open_orders").rows()
    assert len(laptop.stub.of(TOKEN)) == 2


def test_waiting_out_ends(laptop: Roof, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_query, "RETRY_FOR", 0.05)
    laptop.instead["read"] = [Reply(502, b"")] * 20
    with pytest.raises(JayError):
        Jay().query("open_orders")
    assert 1 < len(laptop.stub.of(READ)) < 10


@pytest.mark.parametrize(
    "status, code, kind, more",
    [
        (404, "query_unknown", "QueryUnknown", {}),
        (404, "not_on_project", "NotAllowed", {}),
        (403, "project_closed", "NotAllowed", {}),
        (403, "whole_rows_not_said", "NotAllowed", {}),
        (403, "closed_kinds", "ClosedKinds", {"kinds": ["salary"]}),
        (403, "held_by_rule", "ClosedKinds", {"kinds": ["iban"]}),
        (409, "which_system", "WhichSystem", {"systems": ["erp", "crm"]}),
        (422, "invalid_arguments", "InvalidArguments", {"parameter": "day"}),
        (429, "too_many_requests", "Busy", {}),
        (503, "scan_window", "Busy", {}),
        (503, "held", "Busy", {}),
        (502, "source_refused", "JayError", {}),
        (504, "source_slow", "JayError", {}),
        (500, "internal_error", "JayError", {}),
    ],
)
def test_a_refusal_is_not_repeated_and_has_its_own_class(
    laptop: Roof, status: int, code: str, kind: str, more: dict[str, Any]
) -> None:
    body = {"code": code, "message": "no", **more}
    laptop.instead["read"] = [Reply(status, body, {"Retry-After": "9"})]
    with pytest.raises(getattr(jay_sdk, kind)) as caught:
        Jay().query("open_orders")
    assert len(laptop.stub.of(READ)) == 1
    assert caught.value.code == code
    for name, value in more.items():
        got = getattr(caught.value, name)
        assert got == (value if isinstance(value, str) else tuple(value))
        assert (value if isinstance(value, str) else value[0]) in str(caught.value)
    if kind == "Busy":
        assert caught.value.retry_after == 9 and "9 seconds" in str(caught.value)


@pytest.mark.parametrize("pages", [0, 1])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_query_the_source_refuses_is_asked_once_and_says_who_mends_it(
    laptop: Roof, asynchronous: bool, pages: int
) -> None:
    refused = Reply(502, {"code": "source_refused", "message": "no"})
    laptop.instead["read"] = [Reply(body=page(next="p2"))] * pages + [refused]

    async def read() -> None:
        await AsyncJay().query("open_orders")

    with pytest.raises(JayError) as caught:
        asyncio.run(read()) if asynchronous else Jay().query("open_orders")
    assert len(laptop.stub.of(READ)) == pages + 1
    assert caught.value.code == "source_refused"
    for part in ("will refuse it again", "whoever approved the query in Jay", "does not help"):
        assert part in str(caught.value)


def test_a_company_that_stopped_its_programs_stops_this_one(laptop: Roof) -> None:
    laptop.instead["read"] = [refusal(403, "stopped")]
    with pytest.raises(Stopped):
        Jay().query("open_orders")


def test_a_query_raises_and_track_still_never_does(
    roof: Roof, caplog: pytest.LogCaptureFixture
) -> None:
    pair(roof)
    jay = Jay(report_key="jrp_a_bbbbbbbbbbbb")
    roof.stub.reply = lambda call: Reply(500, {"code": "internal_error", "message": "no"})
    with jay.track("finance__night"):
        pass
    with pytest.raises(JayError):
        jay.query("open_orders")


def test_a_body_cut_short_is_asked_again(laptop: Roof) -> None:
    laptop.instead["read"] = [Reply(200, b'{"query"', more=100, short=True)]
    assert Jay().query("open_orders").rows()
    assert len(laptop.stub.of(READ)) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"reading": "open", "queries": None},
        {"reading": "open", "queries": [{"key": "open_orders"}]},
        {"reading": "open", "queries": [query(params=[{}, {"nom": "x"}])]},
        {"reading": "open", "queries": [query(params=None)]},
        {"queries": []},
    ],
)
@pytest.mark.parametrize("call", ["query", "queries"])
def test_a_list_that_has_not_its_form_is_a_bad_answer(
    laptop: Roof, body: dict[str, Any], call: str
) -> None:
    laptop.instead["queries"] = [Reply(200, body)]
    jay = Jay()
    with pytest.raises(JayError) as caught:
        jay.query("open_orders") if call == "query" else jay.queries()
    assert caught.value.code == "bad_answer"


@pytest.mark.parametrize("systems", [["erp"], ["erp", "crm"]])
def test_which_system_fits_one_system_as_it_fits_several(laptop: Roof, systems: list[str]) -> None:
    body = {"code": "which_system", "message": "no", "systems": systems}
    laptop.instead["read"] = [Reply(409, body)]
    with pytest.raises(jay_sdk.WhichSystem) as caught:
        Jay().query("open_orders")
    assert str(caught.value).endswith(f"with system=: {', '.join(systems)}")
    assert "several" not in str(caught.value) and caught.value.systems == tuple(systems)


# (what Jay is asked for, the program's own asking)
BUSY_ROUTES: dict[str, tuple[str, Callable[[], object]]] = {
    "read": (READ, lambda: Jay().query("open_orders")),
    "queries": ("GET /sdk/v1/queries", lambda: Jay().queries()),
}
BUSY = Reply(429, {"code": "busy", "message": "no"})


@pytest.mark.parametrize("headers", [{}, {"Retry-After": "1"}], ids=["none", "said"])
@pytest.mark.parametrize("name", BUSY_ROUTES)
def test_a_busy_read_or_list_is_waited_out(
    laptop: Roof, name: str, headers: dict[str, str]
) -> None:
    route, asking = BUSY_ROUTES[name]
    laptop.instead[name] = [Reply(429, BUSY.body, headers)] * 2
    began = time.monotonic()
    assert asking()
    assert len(laptop.stub.of(route)) == 3
    assert time.monotonic() - began >= 2 * float(headers.get("Retry-After", 0))


@pytest.mark.parametrize("name", BUSY_ROUTES)
def test_one_that_stays_busy_says_busy_and_when_to_come_back(
    laptop: Roof, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(_query, "RETRY_FOR", 1.5)
    route, asking = BUSY_ROUTES[name]
    laptop.instead[name] = [Reply(429, BUSY.body, {"Retry-After": "1"})] * 50
    with pytest.raises(jay_sdk.Busy) as caught:
        asking()
    assert caught.value.retry_after == 1 and len(laptop.stub.of(route)) == 2


def test_a_read_cancelled_while_it_waits_ends_at_once(laptop: Roof) -> None:
    laptop.instead["read"] = [Reply(429, BUSY.body, {"Retry-After": "30"})] * 2

    async def work() -> None:
        task = asyncio.create_task(AsyncJay().query("open_orders"))
        while not laptop.stub.of(READ):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)  # it is in its wait now
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    began = time.monotonic()
    asyncio.run(work())  # it waits for its threads
    assert time.monotonic() - began < 10 and len(laptop.stub.of(READ)) == 1


@pytest.mark.parametrize(
    ("status", "body", "words"),
    [
        (
            403,
            {"code": "action_refused"},
            "a program that reads, asks or gives tasks needs a pairing made with `--run`; "
            "one that serves functions needs one made without it",
        ),
        (422, {"code": "invalid_arguments", "parameter": "day"}, "(types: `jay.queries()`): day"),
    ],
)
def test_a_refusal_says_what_mends_it(
    laptop: Roof, status: int, body: dict[str, str], words: str
) -> None:
    laptop.instead["read"] = [Reply(status, {"message": "no", **body})]
    with pytest.raises(JayError) as caught:
        Jay().query("open_orders")
    assert words in str(caught.value)


def test_a_serving_server_is_refused_the_list(laptop: Roof) -> None:
    laptop.instead["queries"] = [refusal(403, "action_refused")]
    with pytest.raises(jay_sdk.NotAllowed) as caught:
        Jay().queries()
    assert "needs a pairing made with `--run`" in str(caught.value)


def test_an_unknown_query_is_named_and_shows_no_earlier_error(laptop: Roof) -> None:
    laptop.instead["read"] = [refusal(404, "query_unknown")]
    with pytest.raises(jay_sdk.QueryUnknown) as caught:
        Jay().query("late_order")
    said = str(caught.value)
    assert "`late_order`" in said and "empty until the company's owner has opened reading" in said
    assert caught.value.__cause__ is None and caught.value.__context__ is None
