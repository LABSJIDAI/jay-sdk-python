"""Reading through Jay as a paired machine: the token, the calls, waiting out a restart.

The shapes are in `contract/query.json`.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from . import _session
from ._errors import InvalidArguments, JayError, QueryUnknown, Refused
from ._reading import UNTIL, Cut, UnshownBytes
from ._result import Queries, Query, Result, _as_sent, _bad, _moment
from ._session import as_jay_errors
from ._track import _say

if TYPE_CHECKING:
    from ._client import Jay

READ_WAIT = 120.0  # seconds one call of a read is waited for
MAX_ANSWER = 16 * 1024 * 1024
FIRST_PAUSE = 1.0  # doubles up to 16 seconds
RETRY_FOR = 90.0  # no new try begins later than this: a release's restart is well within it
_now = time.monotonic


_said_sample = False


@as_jay_errors()
def query(
    jay: Jay,
    key: str,
    system: str | None,
    params: dict[str, Any] | None,
    values: dict[str, Any],
    cut: Cut | None = None,
) -> Result:
    cut = cut or Cut()
    given = {**(params or {}), **values}
    if twice := sorted((params or {}).keys() & values.keys()):
        raise _bad(twice[0], "is given twice")
    sent = {name: _as_sent(name, value) for name, value in given.items()}
    waited = [0.0]  # seconds of `busy`, over the whole read: its list and every page
    _check_names(jay, key, system, sent, cut, waited)
    body: dict[str, Any] = {"params": sent, "system": system, "after": None}
    path = f"/sdk/v1/queries/{quote(key, safe='')}/read"

    def get(after: Any) -> dict[str, Any]:
        body["after"] = after
        try:
            return _send(jay, "POST", path, body, cut, busy=True, waited=waited)
        except InvalidArguments:
            jay._listed = None  # it may have changed
            raise
        except QueryUnknown as no:
            from ._access import plain  # here: it loads the keys, which `import jay_sdk` does not

            no.args = (f"asked for `{plain(key)}`: {no}",)
            raise

    pages = _pages(get, ("query", "columns"))
    result = _result(pages)
    global _said_sample
    if result.sample and not _said_sample:
        _said_sample = True
        _say(logging.WARNING, "jay: %s: these rows are made-up samples, not the company's", key)
    return result


def _pages(get: Callable[[Any], dict[str, Any]], same: tuple[str, ...]) -> list[dict[str, Any]]:
    """Every page of one result: `get` takes what the page before gave as `next`."""
    pages: list[dict[str, Any]] = []
    seen: set[str] = set()
    after = None
    try:
        while True:
            page = get(after)
            pages.append(page)
            after = page.get("next")
            if any(page.get(n) != pages[0].get(n) for n in same):
                raise JayError("Jay's next page is not of the same result", "bad_answer")
            if after is None:
                return pages
            if str(after) in seen:
                raise JayError("Jay gave the same next page twice", "bad_answer")
            seen.add(str(after))
    except BaseException:
        _emptied(pages)
        raise


def _emptied(pages: list[dict[str, Any]]) -> None:
    """No row stays in a frame of an error's traceback. The lists are emptied where they
    are, for whoever else holds a page.
    """
    for page in pages:
        if isinstance(rows := page.get("rows"), list):
            rows.clear()


@as_jay_errors()
def queries(jay: Jay, cut: Cut | None = None, waited: list[float] | None = None) -> Queries:
    body = _send(jay, "GET", "/sdk/v1/queries", None, cut or Cut(), busy=True, waited=waited)
    try:
        found = [Query(**{n: one[n] for n in Query.__annotations__}) for one in body["queries"]]
        if not all(isinstance(p["name"], str) for one in found for p in one.params):
            raise TypeError  # the names are checked against before a read
        listed = Queries(found, body["reading"])
        jay._listed = Queries(found, body["reading"])  # apart: the caller may change its own
        return listed
    except (KeyError, TypeError):
        pass
    raise _unusable()


def _check_names(
    jay: Jay, key: str, system: str | None, sent: dict[str, Any], cut: Cut, waited: list[float]
) -> None:
    """The parameters' names against the list, where one query of it fits; else Jay says."""
    for again in (False, True):
        kept = jay._listed
        listed = queries(jay, cut, waited) if kept is None or again else kept
        fit = [q for q in listed if q.key == key and system in (None, q.system)]
        if len(fit) != 1:
            return
        names = [param["name"] for param in fit[0].params]
        wrong = [(n, "is missing") for n in names if n not in sent]
        wrong += [(n, "is not a parameter of this query") for n in sent if n not in names]
        if not wrong:
            return
        if kept is None:
            break
    raise _bad(*wrong[0])


def _result(pages: list[dict[str, Any]]) -> Result:
    failure: JayError
    try:
        return _made(pages)
    except JayError as no:
        failure = no.with_traceback(None)  # its frames held rows
    except (KeyError, TypeError, ValueError, AttributeError):
        failure = _unusable()
    _emptied(pages)
    raise failure  # outside the `except`, whose error may hold a row


def _made(pages: list[dict[str, Any]]) -> Result:
    first = pages[0]
    columns = [{n: c[n] for n in ("name", "type", "kind")} for c in first["columns"]]
    names = [column["name"] for column in columns]
    if twice := next((n for at, n in enumerate(names) if n in names[:at]), None):
        raise JayError(f"Jay's answer has two columns named {twice}", "bad_answer")
    part = [page for page in pages if page["whole"] is not True]
    rows = [row for page in pages for row in page["rows"]]
    if any(not isinstance(row, list) or len(row) != len(columns) for row in rows):
        raise ValueError
    return Result(
        key=first["query"]["key"],
        version=first["query"]["version"],
        system=first["query"]["system"],
        columns=columns,
        rows=rows,
        whole=not part,
        why_part=part[0]["why_part"] if part else None,
        read_at=_moment(first["read_at"]),
        sample=any(page["sample"] for page in pages),
    )


def _unusable() -> Refused:
    return Refused("Jay's answer cannot be used", "bad_answer", status=200)


def _gone(no: Refused) -> bool:
    """Whether Jay was away, so that the same asking may work in a moment."""
    # 408: the body did not come whole, so nothing was done with it
    return (
        no.code == "no_answer"
        or no.status == 408
        or (no.status in (502, 503) and no.code in ("bad_answer", "unavailable"))
    )


def _send(
    jay: Jay,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    cut: Cut,
    *,
    wait: float = READ_WAIT,
    until: float | None = None,
    headers: dict[str, str] | None = None,
    busy: bool = False,
    waited: list[float] | None = None,
    utf8: bool = False,
    file: int = 0,
) -> dict[str, Any]:
    """The answer's object; with `file`, the most bytes of one, `{"file": bytes}`. `utf8`: a
    body whose limit is in bytes goes unescaped.

    A restart of Jay is waited out, not past `until`, and with `busy` another caller's turn too;
    any other refusal is raised at once. `waited`: the seconds of `busy` already waited by the
    asking this is a part of. Inside a call of `serve`, nothing outlasts it.
    """
    session = _session.of(jay)
    started, pause = _now(), FIRST_PAUSE
    waited = [0.0] if waited is None else waited
    data = None
    if body is not None:  # a lone surrogate goes as its escape, for Jay to refuse
        plain = not utf8  # no local holds the words: each step is one expression
        data = UnshownBytes(
            json.dumps(body, ensure_ascii=plain).encode("utf-8", "backslashreplace")
        )
    end = UNTIL.get()
    resent = False
    while True:
        line = min(wait, max(end - _now(), 0.5))
        try:
            return session.send(
                jay, method, path, data, wait=line, cut=cut, most=file or MAX_ANSWER,
                headers=headers, file=bool(file),
            )  # fmt: skip
        except Refused as no:
            pace = max(pause, min(no.retry_after or 0, 30))
            if until is not None:  # the last try is made when the time is up
                pace = min(pace, until - _now())
            turn = busy and no.code == "busy"  # its bound is time waited, not time gone by
            spent = waited[0] if turn else _now() - started
            over = pace <= 0 or spent + pace > RETRY_FOR or _now() + pace >= end
            # a `Retry-After` past all the tries is no restart: it is said at once
            gone = _gone(no) and (no.retry_after or 0) <= RETRY_FOR
            if not (gone or turn) or over or cut.done.wait(pace):
                no.resent = resent
                raise
            resent = resent or gone
            if turn:
                waited[0] += pace
            pause = min(pause * 2, 16.0)
