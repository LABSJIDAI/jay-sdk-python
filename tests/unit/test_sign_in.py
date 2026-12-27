"""Signing in: the browser comes back to this machine once, and the code is exchanged."""

import dataclasses
import logging
import re
import signal
import socket
import sys
import time
import traceback
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import pytest
from issuer import ACCESS, ID, REFRESH, SCOPE, Issuer, ask, back, browser, closed

from jay_sdk._sign_in import SignInError, Tokens, sign_in


def failure(issuer: Issuer, code: str, **options: Any) -> SignInError:
    options.setdefault("open_browser", browser(issuer))
    with pytest.raises(SignInError) as caught:
        sign_in(options.pop("where", issuer.where), **options)
    assert caught.value.code == code
    return caught.value


def test_a_sign_in_from_end_to_end(issuer: Issuer) -> None:
    tokens = sign_in(issuer.where, open_browser=browser(issuer))
    assert (tokens.access, tokens.id) == (ACCESS, ID)
    [asked], [form] = issuer.asked, issuer.forms
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/callback", asked.pop("redirect_uri"))
    assert len(asked.pop("state")) == 43 and len(asked.pop("code_challenge")) == 43
    assert len(form["code_verifier"]) == 43
    assert asked == {
        "response_type": "code",
        "client_id": "cli-1",
        "scope": SCOPE,
        "prompt": "login",
        "code_challenge_method": "S256",
    }
    [headers] = issuer.headers
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    assert "authorization" not in headers
    assert issuer.exchange(form)[0] == 400  # the code is spent


def test_a_spent_code_is_refused(issuer: Issuer) -> None:
    def spent(to: str, state: str, code: str) -> None:
        del issuer.codes[code]
        back(to, state, code)

    error = failure(issuer, "refused", open_browser=browser(issuer, spent))
    assert "invalid_grant" in str(error) and "SERVER-WORDS" not in str(error)


def test_each_sign_in_has_its_own_state_and_verifier(issuer: Issuer) -> None:
    for _ in range(2):
        sign_in(issuer.where, open_browser=browser(issuer))
    one, two = issuer.asked
    assert one["state"] != two["state"] and one["code_challenge"] != two["code_challenge"]


def test_what_is_not_the_answer_gets_404_and_the_wait_goes_on(issuer: Issuer) -> None:
    seen: list[int] = []

    def noisy(to: str, state: str, code: str) -> None:
        right = urlencode({"state": state, "code": code})
        for query in (
            urlencode({"state": "x" * 43, "code": "other"}),
            urlencode({"state": "x" * 43, "error": "access_denied"}),
            urlencode({"state": "é", "code": "other"}),
            urlencode({"code": code}),
            urlencode({"state": state}),
            f"{right}&code=again",
            f"{right}&state={state}",
            "&".join(f"a{n}=1" for n in range(500)),
            "",
        ):
            seen.append(ask(to, query)[0])
        for path in ("/", "/callback/", "/other", "//callback/x"):
            seen.append(ask(to.replace("/callback", path), right)[0])
        for method in ("POST", "PUT", "HEAD", "DELETE", "OPTIONS"):
            seen.append(ask(to, right, method)[0])
        assert back(to, state, code)[0] == 200

    assert sign_in(issuer.where, open_browser=browser(issuer, noisy)).access == ACCESS
    assert seen == [404] * 18


def test_only_the_first_right_answer_counts(issuer: Issuer) -> None:
    codes: list[str] = []

    def twice(to: str, state: str, code: str) -> None:
        codes.append(code)
        assert back(to, state, code)[0] == 200
        assert back(to, state, "another")[0] == 404
        assert ask(to, urlencode({"state": state, "error": "access_denied"}))[0] == 404

    assert sign_in(issuer.where, open_browser=browser(issuer, twice)).access == ACCESS
    assert [form["code"] for form in issuer.forms] == codes


@pytest.mark.parametrize(
    "sent",
    [
        b"SECRET-ECHO\r\n",
        b"POST /SECRET-ECHO\r\n",
        b"GET /SECRET-ECHO HTTP/SECRET-ECHO\r\n",
        b"GET /SECRET-ECHO HTTP/3.0\r\n",
        b"GET /SECRET-ECHO\r\n\r\n",  # HTTP/0.9; 3.10 reads headers for it too
        b"G" * 65537,
        b"GET / HTTP/1.1\r\n" + b"X-SECRET-ECHO: 1\r\n" * 101,
    ],
    ids=["one-word", "0.9-post", "version", "too-new", "0.9", "long-line", "headers"],
)
def test_a_request_that_is_not_one_gets_the_same_404(issuer: Issuer, sent: bytes) -> None:
    got: list[bytes] = []

    def garbled(to: str, state: str, code: str) -> None:
        port = urlsplit(to).port
        assert port is not None
        # no more than the listener reads, so that nothing unread resets the connection
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(sent)
            got.append(b"".join(iter(lambda: sock.recv(65536), b"")))
        back(to, state, code)

    assert sign_in(issuer.where, open_browser=browser(issuer, garbled)).id == ID
    head, _, page = got[0].partition(b"\r\n\r\n")
    assert head.split(b"\r\n")[0].split()[1] == b"404" and page == b""
    assert b"Cache-Control: no-store" in head and b"Referrer-Policy: no-referrer" in head
    assert b"SECRET-ECHO" not in got[0]


def test_a_silent_connection_holds_nobody_up(issuer: Issuer) -> None:
    silent: list[socket.socket] = []

    def behind_it(to: str, state: str, code: str) -> None:
        port = urlsplit(to).port
        assert port is not None
        silent.append(socket.create_connection(("127.0.0.1", port), timeout=10))
        back(to, state, code)

    try:
        assert sign_in(issuer.where, wait=30, open_browser=browser(issuer, behind_it)).id == ID
    finally:
        for sock in silent:
            sock.close()


def test_the_listener_is_closed_before_the_code_is_exchanged(issuer: Issuer) -> None:
    then: list[bool] = []
    issuer.on_token = lambda: then.append(closed(issuer.asked[0]["redirect_uri"]))
    sign_in(issuer.where, open_browser=browser(issuer))
    assert then == [True]


def test_the_page_says_the_window_can_be_closed_and_nothing_else(issuer: Issuer) -> None:
    got: list[tuple[int, dict[str, str], bytes]] = []
    sign_in(issuer.where, open_browser=browser(issuer, lambda *a: got.append(back(*a))))
    [(status, headers, page)] = got
    assert status == 200 and headers["Content-Type"] == "text/html; charset=utf-8"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert b"close this window" in page and len(page) < 300
    asked = issuer.asked[0]
    assert b"script" not in page and b"SECRET" not in page and asked["state"].encode() not in page


@pytest.mark.parametrize("how", ["says no", "raises"])
def test_no_browser_ends_at_once(issuer: Issuer, how: str) -> None:
    seen: list[str] = []

    def none(address: str) -> bool:
        seen.append(issuer.authorize(address)[0])
        if how == "raises":
            raise webbrowser.Error("could not locate runnable browser")
        return False

    started = time.monotonic()
    failure(issuer, "no_browser", wait=300, open_browser=none)
    assert time.monotonic() - started < 5  # not the wait; loose for a loaded machine
    assert closed(seen[0])


def test_nobody_comes_back(issuer: Issuer) -> None:
    seen: list[str] = []
    failure(
        issuer, "timeout", wait=0.3, open_browser=browser(issuer, lambda to, *_: seen.append(to))
    )
    assert closed(seen[0]) and issuer.forms == []


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="no alarm here")
def test_ctrl_c_during_the_wait_closes_the_listener(issuer: Issuer) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    seen: list[str] = []

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    def then_waits(to: str, *_: str) -> None:
        seen.append(to)
        signal.setitimer(signal.ITIMER_REAL, 0.3)

    before = signal.signal(signal.SIGALRM, interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            sign_in(issuer.where, wait=30, open_browser=browser(issuer, then_waits))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    assert closed(seen[0])


@pytest.mark.parametrize(
    ("word", "shown"),
    [("access_denied", True), ("<b>SERVER</b>", False), ("A" * 8, False), ("a" * 65, False)],
)
def test_a_refusal_shows_only_a_plain_word(issuer: Issuer, word: str, shown: bool) -> None:
    def refuses(to: str, state: str, code: str) -> None:
        query = {"state": state, "error": word, "error_description": "SERVER-WORDS", "code": code}
        assert ask(to, urlencode(query))[0] == 200

    error = failure(issuer, "refused", open_browser=browser(issuer, refuses))
    assert (word in str(error)) is shown
    assert "SERVER-WORDS" not in str(error) and issuer.forms == []


@pytest.mark.parametrize(
    "changed",
    [
        {"authorize": "http://jay.example/authorize"},
        {"token": "http://jay.example/token"},
        {"authorize": "file:///etc/passwd"},
        {"token": "https://user@jay.example/token"},
        {"scope": "openid offline_access"},
    ],
)
def test_a_bad_address_opens_nothing(issuer: Issuer, changed: dict[str, str]) -> None:
    where = dataclasses.replace(issuer.where, **changed)
    failure(issuer, "bad_address", where=where, open_browser=lambda _: pytest.fail("opened"))


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((200, {"access_token": ACCESS}), "bad_answer"),
        ((200, {"id_token": ID}), "bad_answer"),
        ((200, {"access_token": ACCESS, "id_token": 7}), "bad_answer"),
        ((200, {"access_token": "a b", "id_token": ID}), "bad_answer"),
        ((200, {"access_token": ACCESS, "id_token": "x" * 8193}), "bad_answer"),
        ((200, {"access_token": "", "id_token": ID}), "bad_answer"),
        ((200, b"not json"), "bad_answer"),
        ((302, {}), "bad_answer"),
        ((500, {"access_token": ACCESS, "id_token": ID}), "bad_answer"),
        ((400, {"error": "invalid_grant"}), "refused"),
        ((401, b""), "refused"),
    ],
)
def test_a_token_answer_that_will_not_do(
    issuer: Issuer, answer: tuple[int, Any], code: str
) -> None:
    issuer.answer = answer
    failure(issuer, code)
    assert len(issuer.forms) == 1  # asked once, and no redirect followed


def test_no_answer_to_the_exchange(issuer: Issuer) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{taken.getsockname()[1]}/token"
    error = failure(issuer, "timeout", where=dataclasses.replace(issuer.where, token=url))
    assert "ConnectionRefusedError" in str(error)


def test_no_secret_is_printed_logged_shown_or_written(
    issuer: Issuer,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.DEBUG)
    tokens = sign_in(issuer.where, open_browser=browser(issuer))
    issuer.answer = (200, {"access_token": ACCESS, "id_token": "bad token", "note": REFRESH})
    error = failure(issuer, "bad_answer")
    out, err = capfd.readouterr()
    said = out + err + caplog.text + repr(tokens) + repr(error)
    said += "".join(traceback.format_exception(error))
    for secret in (ACCESS, ID, REFRESH, "bad token", "SECRET",
                   *(form["code_verifier"] for form in issuer.forms)):  # fmt: skip
        assert secret not in said
    assert error.__context__ is None
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    assert not hasattr(tokens, "refresh")
    assert dataclasses.astuple(tokens) == (ACCESS, ID)
    with pytest.raises(dataclasses.FrozenInstanceError):
        tokens.access = "x"  # type: ignore[misc]
    assert Tokens(ACCESS, ID) == tokens
