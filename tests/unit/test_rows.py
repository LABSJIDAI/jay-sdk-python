"""`Rows`: the sets of a call, as the function gets them."""

import gzip
import socket
import threading
from contextlib import suppress
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from serving import Serving, serving

from jay_sdk import Rows, _client, tool
from jay_sdk._rows import read_sets


def test_the_sets_are_there_before_the_function_begins(jay_side: Serving) -> None:
    got: list[Any] = []

    @tool(effect="read", returns=())
    def total(orders: Rows) -> int:
        """Counts."""
        got.extend(orders)
        return len(orders)

    columns = [{"name": name, "type": kind, "kind": None} for name, kind in (
        ("no", "string"), ("sum", "decimal"), ("due", "date"), ("note", None))]  # fmt: skip
    rows = [["A-1", "10.50", "2026-12-31", None]] * 2000  # over 64 KB
    call = jay_side.queue("total", rows=["orders"])
    jay_side.sets[call] = {"orders": {"columns": columns, "rows": rows}}
    with serving(jay_side, [total]):
        assert jay_side.ended(call) == {"outcome": "done", "result": 2000}
    assert got[0] == {"no": "A-1", "sum": Decimal("10.50"), "due": date(2026, 12, 31), "note": None}
    [asked] = jay_side.stub.of("GET /sdk/v1/calls/{call_id}/rows")
    assert asked.query["claim_id"] == jay_side.given[0]["claim_id"]


def test_a_packed_answer_is_not_unpacked_past_its_limit() -> None:
    packed = bytearray(gzip.compress(bytes(10_000_000)))
    assert len(_client._unzipped(packed, 1000)) == 1001


@pytest.mark.parametrize("packed", [False, True], ids=["plain", "gzip"])
def test_an_answer_with_no_length_said_is_not_read_past_its_limit(packed: bool) -> None:
    body = b'{"a": "' + b"x" * 5_000_000 + b'"}'
    head = b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
    if packed:
        body, head = gzip.compress(body), head + b"Content-Encoding: gzip\r\n"
    listening = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        with listening, listening.accept()[0] as line:
            line.recv(65536)
            with suppress(OSError):  # the caller has read enough and gone
                line.sendall(head + b"\r\n" + body)

    server = threading.Thread(target=answer)
    server.start()
    url = f"http://127.0.0.1:{listening.getsockname()[1]}/"
    said = _client.call(url, method="GET", body=None, headers={}, bearer=None, direct=True,
                        wait=5, secrets=(), max_answer=100_000)  # fmt: skip
    server.join(5)
    assert said.status == 200 and said.body is None


def test_money_is_a_decimal_whatever_its_type_says() -> None:
    types = ("float", "decimal", "integer", "string", None)
    columns = [{"name": str(one), "type": one, "kind": "money"} for one in types]
    columns.append({"name": "ratio", "type": "float", "kind": "quantity"})
    rows = [[0.1, "0.2", 3, "4.50", 0.3, 0.1], [None] * 6,
            ["***", "NaN", "Infinity", "", True, 1.5]]  # fmt: skip
    first, empty, odd = read_sets({"s": {"columns": columns, "rows": rows}})["s"]
    money = [first[str(one)] for one in types]
    assert money == [Decimal(one) for one in ("0.1", "0.2", "3", "4.50", "0.3")]
    assert all(type(value) is Decimal for value in money)
    assert type(first["ratio"]) is float and first["ratio"] == 0.1
    assert set(empty.values()) == {None}
    # what is no finite number stays as it came, so that a sum over it fails aloud
    assert [odd[str(one)] for one in types] == ["***", "NaN", "Infinity", "", True]


def test_fetching_the_sets_counts_against_the_calls_time(jay_side: Serving) -> None:
    ran: list[int] = []

    @tool(effect="read", returns=())
    def total(orders: Rows) -> int:
        """Counts."""
        ran.append(1)
        return 0

    jay_side.hold_rows.clear()
    call = jay_side.queue("total", rows=["orders"], seconds=0.2)
    jay_side.sets[call] = {"orders": {"columns": [], "rows": []}}
    with serving(jay_side, [total]):
        assert jay_side.ended(call) == {"outcome": "timed_out"}
        jay_side.hold_rows.set()
    assert ran == []
