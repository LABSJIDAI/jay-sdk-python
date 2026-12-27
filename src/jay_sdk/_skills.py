"""An agent's skills: `<folder>/<name>/SKILL.md`, in the open format other assistants read.

A file's head, between two `---` lines, says `name` and `description`; the rest is the body.
No word of a skill goes into an error or a log: a fault is told by file and line.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path

from ._errors import JayError
from ._tool import MAX_DESCRIPTION, MAX_NAME
from ._track import _say

MAX_SKILLS = 10
MAX_SKILL_BYTES = 32768  # of one body
MAX_SKILLS_BYTES = 131072  # of all the bodies
SLUG = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
_SENT = ("name", "description")
_NOT_SENT = ("license", "compatibility", "metadata", "allowed-tools")  # of the format too

# Jay's own rule of a character nobody sees, so that a yes is to what was read.
_UNSEEN = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
    "\U000e0100-\U000e01ef]"
)
_PICTURE = re.compile(r"(?<=[^\s\ufe0f])\ufe0f")  # one that draws the sign before it as a picture


def length(text: str) -> int:
    """Its length as Jay measures it: after NFC."""
    return len(unicodedata.normalize("NFC", text))


def unseen(text: str) -> str | None:
    """The first character of `text` that nobody sees, as `U+202E`; a line's end is one."""
    for c in text:
        if unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" or _UNSEEN.match(c):
            return f"U+{ord(c):04X}"
    return None


def _no(path: Path, line: int, code: str, words: str) -> JayError:
    return JayError(f"{path}, line {line}: {words}", code)


@functools.cache  # two reads of one file never differ in one process
def _text(path: Path) -> str:
    return path.read_text("utf-8-sig")


def _value(said: str) -> str | None:
    """A head's value of one line; None where another reader could take it otherwise."""
    if said.startswith('"'):
        try:
            value = json.loads(said)
        except ValueError:
            return None
        return value if isinstance(value, str) else None
    if said.startswith("'"):
        return said[1:-1].replace("''", "'") if len(said) > 1 and said.endswith("'") else None
    # ` #` begins a comment to another reader
    if said.startswith((">", "|", "[", "{", "&", "*", "!", "#")) or re.search(r"\s#", said):
        return None
    return said


def _bytes(text: str) -> int:
    return len(unicodedata.normalize("NFC", text).encode())


def _parse(path: Path, text: str) -> dict[str, str]:
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        raise _no(path, 1, "shape_refused", "it begins with ---, then name and description")
    head: dict[str, str] = {}
    at: dict[str, int] = {}
    key = ""
    for number, line in enumerate(lines[1:], 2):
        if line.rstrip() == "---":
            break
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith((" ", "\t", "- ")):
            if key in _NOT_SENT:
                continue
            raise _no(path, number, "shape_refused", "write a value on its key's own line")
        key, colon, said = line.partition(":")
        if not colon:
            raise _no(path, number, "shape_refused", "not `key: value`")
        if key not in _SENT + _NOT_SENT:
            raise _no(path, number, "shape_refused", "a field Jay does not know")
        if key in at:
            raise _no(path, number, "shape_refused", "said twice")
        at[key] = number
        if key in _NOT_SENT:
            _say(logging.WARNING, "jay: %s: %s is not sent", path, key)
            continue
        value = _value(said.strip())
        if value is None:
            why = "write it as plain text, or in quotes, on one line"
            raise _no(path, number, "shape_refused", why)
        head[key] = value.strip()
    else:
        raise _no(path, len(lines), "shape_refused", "the --- that ends its head is missing")

    name, words = head.get("name", ""), head.get("description", "")
    if len(name) > MAX_NAME or not SLUG.fullmatch(name):
        why = f"a name is {SLUG.pattern}, {MAX_NAME} characters at most"
        raise _no(path, at.get("name", 1), "name_refused", why)
    where = at.get("description", 1)
    if not words:
        raise _no(path, where, "words_missing", "say in `description` what it is for")
    if length(words) > MAX_DESCRIPTION:
        raise _no(path, where, "too_long", f"over {MAX_DESCRIPTION} characters")
    if code := unseen(words):
        raise _no(path, where, "words_refused", f"a character nobody sees, {code}")
    for place, line in enumerate(lines[number:], number + 1):
        if code := unseen(_PICTURE.sub("", line).replace("\t", " ")):
            raise _no(path, place, "words_refused", f"a character nobody sees, {code}")
    body = "\n".join(lines[number:]).strip()
    if not body:
        raise _no(path, number, "words_missing", "there is nothing under its head")
    if _bytes(body) > MAX_SKILL_BYTES:
        raise _no(path, number, "too_long", f"its body is over {MAX_SKILL_BYTES} bytes")
    return {"name": name, "description": words, "body": body}


def _not_sent(path: Path) -> None:
    _say(logging.WARNING, "jay: %s is not sent: a skill is the text of its SKILL.md", path)


def _listed(folder: Path, watched: Callable[[Path], None]) -> list[Path]:
    watched(folder)  # a file added to it is a change too
    return sorted(one for one in folder.iterdir() if not one.name.startswith("."))


def _inside(path: Path, root: Path) -> Path:
    """`path`, refused where a link takes it out of the skills folder."""
    if not path.resolve().is_relative_to(root):
        raise JayError(f"{path}: a link leads it out of the skills folder", "shape_refused")
    return path


def read(folder: Path, watched: Callable[[Path], None] = lambda path: None) -> list[dict[str, str]]:
    """The skills of `folder`, by name. `watched` is told each path before it is read."""
    found: dict[str, dict[str, str]] = {}
    try:
        root = folder.resolve()
        for one in _listed(folder, watched):
            if not one.is_dir():
                _not_sent(one)
                continue
            inside = _listed(_inside(one, root), watched)
            # by the listed name, so that a Mac and a Linux server declare the same
            path = next((each for each in inside if each.name == "SKILL.md"), None)
            for other in inside:
                if other != path:
                    _not_sent(other)
            if path is None or not _inside(path, root).is_file():
                _not_sent(one)
                continue
            watched(path)
            try:
                text = _text(path.resolve())
            except UnicodeError:  # its own words would hold the text
                raise JayError(f"{path}: it is not UTF-8 text", "shape_refused") from None
            skill = _parse(path, text)
            if skill["name"] in found:
                raise _no(path, 1, "name_taken", "there is a skill of this name")
            found[skill["name"]] = skill
    except OSError as error:
        why = f"it cannot be read: {error.strerror} ({error.filename})"
        raise JayError(why, "words_missing") from None
    if not found:
        raise JayError(f"{folder}: there is no <name>/SKILL.md in it", "words_missing")
    if len(found) > MAX_SKILLS:
        raise JayError(f"{folder}: {MAX_SKILLS} skills at most", "too_large")
    if sum(_bytes(one["body"]) for one in found.values()) > MAX_SKILLS_BYTES:
        why = f"{folder}: the bodies are over {MAX_SKILLS_BYTES} bytes together"
        raise JayError(why, "too_long")
    return [found[name] for name in sorted(found)]
