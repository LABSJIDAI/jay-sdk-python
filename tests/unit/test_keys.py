"""The key a machine pairs with: its file, its fingerprint and the proof it signs."""

import base64
import json
import logging
import os
import stat
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from server import KEY

from jay_sdk import _keys
from jay_sdk._keys import KeyFileError, Pairing

ADDRESS = "https://jay.example"
posix = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="no owners or modes here")


@pytest.fixture
def base(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture(params=[0o000, 0o777])
def umask(request: pytest.FixtureRequest) -> Iterator[None]:
    before = os.umask(request.param)
    yield
    os.umask(before)


def paired(base: Path, name: str = "build box", kind: str = "server") -> Pairing:
    pairing = _keys.new(name, kind, ADDRESS)
    _keys.write(base, pairing)
    return pairing


def file_of(base: Path) -> Path:
    [found] = _keys.folder(base, ADDRESS).glob("*.json")
    return found


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_what_is_written_is_read(base: Path) -> None:
    pairing = paired(base)
    pairing.machine_id, pairing.audience, pairing.until = "m-1", "aud-1", "2027-01-01"
    _keys.write(base, pairing)
    assert _keys.read(base, ADDRESS, "build box") == pairing
    assert _keys.names(base, ADDRESS) == ["build box"]
    _keys.remove(base, ADDRESS, "build box")
    _keys.remove(base, ADDRESS, "build box")  # gone already is gone
    assert _keys.read(base, ADDRESS, "build box") is None
    assert _keys.names(base, ADDRESS) == []


def test_nothing_is_there_before_a_write_and_reading_makes_nothing(base: Path) -> None:
    assert _keys.read(base, ADDRESS, "a") is None and _keys.names(base, ADDRESS) == []
    _keys.remove(base, ADDRESS, "a")
    assert not base.exists()


def test_the_folder_is_by_the_address(base: Path) -> None:
    found = _keys.folder(base, ADDRESS)
    assert found.parent == base / "machines" and len(found.name) == 32
    assert found.name != _keys.folder(base, "https://other.example").name
    paired(base)
    assert _keys.read(base, "https://other.example", "build box") is None


def test_each_pairing_has_a_key_of_its_own_and_hides_it(base: Path) -> None:
    one, two = paired(base, "one"), paired(base, "two", "laptop")
    assert one.private != two.private and len(one.private) == 32
    assert (one.machine_id, one.audience, one.until) == (None, None, None)
    assert "private" not in repr(one) and repr(one.private) not in repr(one)
    assert _keys.names(base, ADDRESS) == ["one", "two"]
    assert len(unb64(_keys.public(one))) == 32 and "=" not in _keys.public(one)


@pytest.mark.parametrize("name", ["", "../x", "a/b", "a\\b", ".x", " x", "a" * 65, "a\n", "é"])
def test_a_name_is_never_a_path(base: Path, name: str) -> None:
    uses: tuple[Callable[[], object], ...] = (
        lambda: _keys.new(name, "server", ADDRESS),
        lambda: _keys.write(base, Pairing(name, "server", ADDRESS, b"x" * 32)),
        lambda: _keys.read(base, ADDRESS, name),
        lambda: _keys.remove(base, ADDRESS, name),
    )
    for use in uses:
        with pytest.raises(ValueError, match="name"):
            use()
    assert not base.exists()


@posix
def test_the_folders_and_the_file_are_the_users_alone(base: Path, umask: None) -> None:
    paired(base)
    mode = {p: stat.S_IMODE(p.stat().st_mode) for p in (file_of(base), *file_of(base).parents[:3])}
    assert list(mode.values()) == [0o600, 0o700, 0o700, 0o700]


@posix
@pytest.mark.parametrize(
    ("up", "mode", "right"),
    [(0, 0o640, "0600"), (1, 0o750, "0700"), (2, 0o701, "0700"), (3, 0o777, "0700")],
)
def test_what_is_open_to_others_is_refused(base: Path, up: int, mode: int, right: str) -> None:
    pairing = paired(base)
    path = [file_of(base), *file_of(base).parents][up]
    path.chmod(mode)
    with pytest.raises(KeyFileError, match=right) as caught:
        _keys.read(base, ADDRESS, "build box")
    assert str(path) in str(caught.value)
    if up:
        with pytest.raises(KeyFileError, match=right):
            _keys.write(base, pairing)
        with pytest.raises(KeyFileError, match=right):
            _keys.names(base, ADDRESS)
        assert stat.S_IMODE(path.stat().st_mode) == mode  # said, not mended


@posix
@pytest.mark.parametrize(("up", "right"), [(0, "0600"), (1, "0700"), (2, "0700"), (3, "0700")])
def test_what_is_another_users_is_refused(
    base: Path, monkeypatch: pytest.MonkeyPatch, up: int, right: str
) -> None:
    if sys.platform == "win32":  # the type checker does not read the mark above
        return
    paired(base)
    theirs = [file_of(base), *file_of(base).parents][up]
    real = os.lstat

    def lstat(path: str | Path) -> os.stat_result:
        found = real(path)
        if Path(path) != theirs:
            return found
        fields = list(found)
        fields[stat.ST_UID] = os.geteuid() + 1
        return os.stat_result(fields)

    monkeypatch.setattr(os, "lstat", lstat)
    with pytest.raises(KeyFileError, match=right) as caught:
        _keys.read(base, ADDRESS, "build box")
    assert str(caught.value).startswith(f"{theirs} must be")


@posix
def test_a_link_in_the_files_place_is_not_followed(base: Path, tmp_path: Path) -> None:
    pairing = paired(base)
    path, elsewhere = file_of(base), tmp_path / "elsewhere"
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    with pytest.raises(KeyFileError, match="0600"):
        _keys.read(base, ADDRESS, "build box")
    assert _keys.names(base, ADDRESS) == []
    before = elsewhere.read_bytes()
    pairing.machine_id = "m-2"
    _keys.write(base, pairing)  # the link is replaced, what it led to is not written
    assert not path.is_symlink() and elsewhere.read_bytes() == before


@posix
def test_a_link_in_the_folders_place_is_not_followed(base: Path, tmp_path: Path) -> None:
    pairing = paired(base)
    folder = _keys.folder(base, ADDRESS)
    folder.rename(tmp_path / "elsewhere")
    folder.symlink_to(tmp_path / "elsewhere")
    uses: tuple[Callable[[], object], ...] = (
        lambda: _keys.read(base, ADDRESS, "build box"),
        lambda: _keys.write(base, pairing),
    )
    for use in uses:
        with pytest.raises(KeyFileError, match="0700"):
            use()


_KILLED = """
import os, sys
from pathlib import Path
from jay_sdk import _keys
base, address = Path(sys.argv[1]), sys.argv[2]
pairing = _keys.read(base, address, "build box")
pairing.machine_id = "new"
os.replace = lambda *_: os._exit(9)  # written beside, not yet renamed
_keys.write(base, pairing)
"""


def test_a_kill_between_the_write_and_the_rename_leaves_the_old_file(base: Path) -> None:
    paired(base)
    before = file_of(base).read_bytes()
    done = subprocess.run([sys.executable, "-c", _KILLED, str(base), ADDRESS], timeout=30)
    assert done.returncode == 9
    assert file_of(base).read_bytes() == before
    assert _keys.names(base, ADDRESS) == ["build box"]
    [left] = _keys.folder(base, ADDRESS).glob("*.tmp")
    # it holds a key, so it does not lie there for good
    os.utime(left, (time.time() - 7200,) * 2)
    paired(base, "another")
    assert not left.exists()


def test_remove_leaves_nothing_of_a_killed_write(base: Path) -> None:
    pairing = paired(base)
    paired(base, "another")
    subprocess.run([sys.executable, "-c", _KILLED, str(base), ADDRESS], timeout=30)
    where = _keys.folder(base, ADDRESS)
    assert list(where.glob("*.tmp"))
    _keys.remove(base, ADDRESS, "build box")
    assert list(where.glob("*.tmp")) == []
    secret = base64.urlsafe_b64encode(pairing.private).rstrip(b"=")
    assert not any(secret in path.read_bytes() for path in where.iterdir())
    assert _keys.names(base, ADDRESS) == ["another"]


def test_a_write_going_on_during_a_remove_still_lands(
    base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairing = paired(base)
    real = os.replace

    def replace(source: Path, target: Path) -> None:
        monkeypatch.setattr(os, "replace", real)
        _keys.remove(base, ADDRESS, "another")  # takes what was written beside
        real(source, target)

    pairing.machine_id = "m-2"
    monkeypatch.setattr(os, "replace", replace)
    _keys.write(base, pairing)
    assert _keys.read(base, ADDRESS, "build box") == pairing
    assert list(_keys.folder(base, ADDRESS).glob("*.tmp")) == []


@pytest.mark.parametrize(
    "spoil",
    [
        lambda data: b"",
        lambda data: b"{" + data,
        lambda data: data[:-9],
        lambda data: b"\xff" + data,
        lambda data: b"[]",
        lambda data: data + b" " * 5000,
        lambda data: data.replace(b'"private": "', b'"private": "A'),
        lambda data: data.replace(b'"server"', b'"toaster"'),
        lambda data: data.replace(b'"build box"', b'"other"'),
        lambda data: data.replace(b"jay.example", b"evil.example"),
        lambda data: data.replace(b'"machine_id": null', b'"machine_id": 7'),
    ],
)
def test_a_file_that_is_not_whole_is_named_and_never_shown(base: Path, spoil: object) -> None:
    pairing = paired(base)
    path = file_of(base)
    secret = json.loads(path.read_bytes())["private"]
    path.write_bytes(spoil(path.read_bytes()))  # type: ignore[operator]
    with pytest.raises(KeyFileError) as caught:
        _keys.read(base, ADDRESS, "build box")
    said = "".join(traceback.format_exception(caught.value))
    assert str(path) in str(caught.value)
    assert secret not in said and repr(pairing.private) not in said
    assert caught.value.__context__ is None
    assert _keys.names(base, ADDRESS) == []


@pytest.mark.parametrize(
    ("public", "seen"),
    [
        ("11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo", "69Z55-RX3CL-K84SM-DZ3C2"),
        ("PUAXw-hDiVqStwqnTRt-vJyYLM8uxJaMwM1V8Sr0Zgw", "99VK9-N78AJ-LMY34-LLJJV"),
        ("A" * 43, "ETN9P-DHSEC-YRGV6-HS87S"),
    ],
)
def test_the_fingerprint(public: str, seen: str) -> None:
    assert _keys.fingerprint(public) == seen


def test_the_proof_is_signed_by_the_key_and_says_what_it_should() -> None:
    pairing = _keys.new("a", "server", ADDRESS)
    pairing.machine_id, pairing.audience = "m-1", "aud-1"
    proof = _keys.assertion(pairing, 1_800_000_000.9)
    head, claims, signature = proof.split(".")
    key = Ed25519PublicKey.from_public_bytes(unb64(_keys.public(pairing)))
    key.verify(unb64(signature), f"{head}.{claims}".encode())  # raises if it is not so
    assert unb64(head) == b'{"alg":"EdDSA","typ":"JWT"}' and "=" not in proof
    said = json.loads(unb64(claims))
    jti = said.pop("jti")
    assert len(jti) == 22
    assert said == {
        "iss": "m-1",
        "sub": "m-1",
        "aud": "aud-1",
        "iat": 1_800_000_000,
        "exp": 1_800_000_060,
    }
    again = json.loads(unb64(_keys.assertion(pairing, 1_800_000_000).split(".")[1]))
    assert again["jti"] != jti


@pytest.mark.parametrize("without", ["machine_id", "audience"])
def test_a_key_that_is_not_paired_signs_nothing(without: str) -> None:
    pairing = _keys.new("a", "server", ADDRESS)
    pairing.machine_id, pairing.audience = "m-1", "aud-1"
    setattr(pairing, without, None)
    with pytest.raises(ValueError):
        _keys.assertion(pairing, 0)


def test_the_key_and_its_proof_are_printed_logged_and_written_nowhere_else(
    base: Path, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    pairing = paired(base)
    pairing.machine_id, pairing.audience = "m-1", "aud-1"
    _keys.write(base, pairing)
    assert _keys.read(base, ADDRESS, "build box") == pairing
    assert _keys.names(base, ADDRESS) == ["build box"]
    proof = _keys.assertion(pairing, 0)
    private = json.loads(file_of(base).read_bytes())["private"]
    said = "".join(capfd.readouterr()) + caplog.text + repr(pairing)
    assert private not in said and proof not in said
    holding = [p for p in base.rglob("*") if p.is_file() and private.encode() in p.read_bytes()]
    assert holding == [file_of(base)]
    assert proof.encode() not in file_of(base).read_bytes()


def _python(code: str) -> None:
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_without_the_extra_it_says_what_to_install() -> None:
    _python(
        "import sys\n"
        "sys.modules['cryptography'] = None\n"
        "from jay_sdk import _keys\n"
        "pairing = _keys.Pairing('a', 'server', 'x', b'x' * 32, 'm', 'aud')\n"
        "for use in (lambda: _keys.new('a', 'server', 'x'), lambda: _keys.public(pairing),\n"
        "            lambda: _keys.assertion(pairing, 0)):\n"
        "    try:\n"
        "        use()\n"
        "    except _keys.MissingExtra as missing:\n"
        "        assert 'the \"cli\" extra' in str(missing), missing\n"
        "    else:\n"
        "        raise AssertionError('made with no cryptography')\n"
    )


def test_importing_the_package_loads_none_of_it() -> None:
    _python(
        "import sys\n"
        "from jay_sdk import Jay\n"
        "from jay_sdk.testing import FakeJay\n"
        f"Jay(report_key={KEY!r}, base_url='https://jay.example')\n"
        "names = ('cryptography', 'jay_sdk._sign_in', 'jay_sdk._keys', 'http.server',\n"
        "         'webbrowser')\n"
        "loaded = [n for n in names if n in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
