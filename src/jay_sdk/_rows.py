"""The sets of a call, as a function gets them: one dict for each row."""

from __future__ import annotations

from typing import Any

from ._result import _READERS, _as_money


# The column's type as `contract/calls.json` names it; what is not here stays as it came.
def read_sets(sets: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Raises for a set that is not as the contract has it; the error may hold a value."""
    return {name: _rows(one["columns"], one["rows"]) for name, one in sets.items()}


def _rows(columns: list[dict[str, Any]], rows: list[list[Any]]) -> list[dict[str, Any]]:
    names = [column["name"] for column in columns]
    readers = [
        _as_money if column["kind"] == "money" else _READERS.get(column["type"] or "")
        for column in columns
    ]
    return [
        {
            name: value if read is None or value is None else read(value)
            for name, read, value in zip(names, readers, row, strict=True)
        }
        for row in rows
    ]
