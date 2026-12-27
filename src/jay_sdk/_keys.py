"""The key this machine pairs with Jay, one file for each pairing, and the proof it signs.

The file holds the private key, so it and the folders over it are the user's alone, and one
that is not is refused, not mended: someone else may already have read it. On Windows there
are no modes, and the user's own profile folder is the guard.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from ._disk import _NOFOLLOW, movable, owned, sweep, write_whole

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}")
_KINDS = ("laptop", "server")
_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_MAX_FILE = 4096


class KeyFileError(Exception):
    """A key's file or folder that cannot be used; the message names it, never what it holds."""


class MissingExtra(ImportError):
    """What pairing needs is not installed."""


@dataclass
class Pairing:
    name: str
    kind: str  # "laptop" or "server"
    address: str
    private: bytes = field(repr=False)
    machine_id: str | None = None
    audience: str | None = None
    until: str | None = None
    code: str | None = None  # a server's: the public part of the code this key was sent with


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def folder(base: Path, address: str) -> Path:
    return base / "machines" / hashlib.sha256(address.encode()).hexdigest()[:32]


def new(name: str, kind: str, address: str) -> Pairing:
    """A pairing not yet known to Jay, with a key pair of its own."""
    _check(name, kind)
    return Pairing(name, kind, address, _ed25519().generate().private_bytes_raw())


@contextmanager
def _in_state() -> Iterator[None]:
    try:
        yield
    except OSError as failure:
        said = f"the state folder cannot be used ({type(failure).__name__})"
        raise KeyFileError(said) from None


def write(base: Path, pairing: Pairing, *, waiting: bool = False) -> None:
    """`waiting`: beside the pairing of this name, which stays as it is."""
    _check(pairing.name, pairing.kind)
    path = _path(base, pairing.address, pairing.name, waiting)
    data = {**asdict(pairing), "private": b64url(pairing.private)}
    with _in_state():
        _usable(base, path.parent, make=True)
        sweep(path.parent, os.listdir(path.parent))  # what a killed write left holds a key
        write_whole(path, json.dumps(data).encode())


def read(base: Path, address: str, name: str, *, waiting: bool = False) -> Pairing | None:
    _check(name)
    path = _path(base, address, name, waiting)
    with _in_state():
        if not _usable(base, path.parent):
            return None
        pairing = _load(path)
    if pairing is not None and (pairing.name, pairing.address) != (name, address):
        _not_whole(path)
    return pairing


def names(base: Path, address: str, *, strict: bool = False) -> list[str]:
    """The pairings with this address. A file that cannot be used is left out, or with
    `strict` is raised for.
    """
    where = folder(base, address)
    found = []
    with _in_state():
        if not _usable(base, where):
            return []
        for path in sorted(where.glob("*.json")):
            try:
                pairing = _load(path)
                # one that stands in another's file, or for another address, is not listed
                if pairing and (pairing.address != address or path.name != _file(pairing.name)):
                    _not_whole(path)
            except KeyFileError:
                if strict:
                    raise
                continue
            if pairing:
                found.append(pairing.name)
    return sorted(found)


def discard(base: Path, address: str, name: str) -> None:
    """Drop the key that waits beside a pairing."""
    _check(name)
    path = _path(base, address, name, waiting=True)
    with _in_state():
        if _usable(base, path.parent):
            path.unlink(missing_ok=True)


def remove(base: Path, address: str, name: str) -> None:
    _check(name)
    path = _path(base, address, name)
    with _in_state():
        if _usable(base, path.parent):
            path.unlink(missing_ok=True)
            discard(base, address, name)
            # What a killed write left holds a key. One going on now writes again
            # (`write_whole`), so the two need not be told apart.
            sweep(path.parent, os.listdir(path.parent), age=0)


def public(pairing: Pairing) -> str:
    key = _ed25519().from_private_bytes(pairing.private)
    return b64url(key.public_key().public_bytes_raw())


def fingerprint(public: str) -> str:
    """What a person compares by eye: the first 100 bits of the key's SHA-256."""
    raw = base64.urlsafe_b64decode(public + "=" * (-len(public) % 4))
    bits = int.from_bytes(hashlib.sha256(raw).digest(), "big") >> 156
    seen = "".join(_ALPHABET[bits >> shift & 31] for shift in range(95, -1, -5))
    return "-".join(seen[at : at + 5] for at in range(0, 20, 5))


def assertion(pairing: Pairing, now: float) -> str:
    """The JWT that proves, for one minute, that this machine holds its key."""
    if not pairing.machine_id or not pairing.audience:
        raise ValueError("this pairing is not finished: it has no machine id or audience")
    claims = {
        "iss": pairing.machine_id,
        "sub": pairing.machine_id,
        "aud": pairing.audience,
        "jti": secrets.token_urlsafe(16),
        "iat": int(now),
        "exp": int(now) + 60,
    }
    signed = ".".join(
        b64url(json.dumps(part, separators=(",", ":")).encode())
        for part in ({"alg": "EdDSA", "typ": "JWT"}, claims)
    )
    key = _ed25519().from_private_bytes(pairing.private)
    return f"{signed}.{b64url(key.sign(signed.encode()))}"


def _ed25519() -> type[Ed25519PrivateKey]:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        raise MissingExtra(
            'pairing needs the "cli" extra of jay-sdk: see "Install" in its README'
        ) from None
    return Ed25519PrivateKey


def _check(name: str, kind: str = "server") -> None:
    if not _NAME.fullmatch(name):
        raise ValueError(
            "a name is 1 to 64 of A-Z a-z 0-9 . _ - and spaces, beginning with a letter or digit"
        )
    if kind not in _KINDS:
        raise ValueError("a pairing is a laptop or a server")


def _path(base: Path, address: str, name: str, waiting: bool = False) -> Path:
    path = folder(base, address) / _file(name)
    return path.with_suffix(".new") if waiting else path  # `.new` is listed as no pairing


def _file(name: str) -> str:
    return f"{hashlib.sha256(name.encode()).hexdigest()[:32]}.json"  # no name is ever a path


def _usable(base: Path, where: Path, make: bool = False) -> bool:
    """Whether the folder of the keys is there; raises for one that is not safely the user's."""
    if make:
        base.parent.mkdir(parents=True, exist_ok=True)
    for path in (base, where.parent, where):
        if make:
            with suppress(FileExistsError):
                os.mkdir(path, 0o700)
                os.chmod(path, 0o700)  # whatever the umask took
        try:
            found = os.lstat(path)
        except FileNotFoundError:
            return False
        # The state folder itself may be one the user made, open to others' reading or its
        # group's writing (a mounted volume). Every level below must be the user's own with
        # 0700 or 0600: the group can move the keys away, never read one or put one there.
        if path == base:
            bad = not owned(found, 0) or (hasattr(os, "geteuid") and movable(found))
        else:
            bad = _others(found)
        if bad or not stat.S_ISDIR(found.st_mode):  # a link too: it is not followed
            raise KeyFileError(f"{path} must be a folder of your own with mode 0700")
    return True


def _others(found: os.stat_result) -> bool:
    """Whether someone else owns it, or may open it."""
    return hasattr(os, "geteuid") and (not owned(found) or bool(found.st_mode & 0o077))


def _not_whole(path: Path) -> NoReturn:
    raise KeyFileError(f"{path} is not a whole key file; delete it and pair again")


def _load(path: Path) -> Pairing | None:
    try:
        found = os.lstat(path)
        if not stat.S_ISREG(found.st_mode) or _others(found):
            raise KeyFileError(f"{path} must be a file of your own with mode 0600")
        with os.fdopen(os.open(path, os.O_RDONLY | _NOFOLLOW), "rb") as file:
            raw = file.read(_MAX_FILE + 1)
    except FileNotFoundError:
        return None
    except OSError as failure:
        raise KeyFileError(f"{path} cannot be read ({type(failure).__name__})") from None
    pairing = _parse(raw) if len(raw) <= _MAX_FILE else None
    if pairing is None:
        _not_whole(path)
    return pairing


def _parse(raw: bytes) -> Pairing | None:
    """Apart, so that no error of the decoder's, which holds the text, is kept."""
    try:
        data = json.loads(raw)
        encoded = data.pop("private")
        private = base64.urlsafe_b64decode(encoded + "=")
        pairing = Pairing(private=private, **data)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, binascii.Error):
        return None
    texts = (pairing.name, pairing.address)
    rest = (pairing.machine_id, pairing.audience, pairing.until, pairing.code)
    whole = (
        len(private) == 32
        and all(isinstance(text, str) for text in texts)
        and all(text is None or isinstance(text, str) for text in rest)
        and pairing.kind in _KINDS
        and _NAME.fullmatch(pairing.name) is not None
    )
    return pairing if whole else None
