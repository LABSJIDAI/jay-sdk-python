"""The `jay` command. It ends with 0 done, 1 refused or unanswered, 2 used or set up wrongly,
130 for Ctrl-C.
"""

from __future__ import annotations

import argparse
import errno
import os
import re
import sys
from typing import NoReturn

from . import _dev, _doctor, _init, _keys, _login, _machine
from ._access import Usage
from ._errors import JayError
from ._sign_in import SignInError

_SIGN_IN = {
    "no_browser": "no browser can be opened here. A server is paired with `jay machine enroll`, "
    "with a code that `jay machine code` makes on your own computer",
    "no_listener": "no way back for the browser could be opened on 127.0.0.1",
    "timeout": "nobody signed in within five minutes",
    "refused": "the sign-in server refused",
    "bad_answer": "the sign-in server's answer cannot be used",
    "bad_address": "Jay names a sign-in server that cannot be used",
}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # whoever typed a code where none is taken does not get it printed back
        super().error(re.sub(r"\b(mach|act|jmt|jrp)_[^\s'\"]+", r"\1_...", message))


def _name(value: str) -> str:
    if not _keys._NAME.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "a name is 1 to 64 of A-Z a-z 0-9 . _ - and spaces, beginning with a letter or digit"
        )
    return value


def _parser() -> argparse.ArgumentParser:
    top = _Parser(prog="jay", allow_abbrev=False, description="Pair this computer with Jay.")
    commands = top.add_subparsers(dest="command", required=True)

    def command(
        within: argparse._SubParsersAction[_Parser],
        word: str,
        says: str,
        named: str = "the pairing's name (default: the host's)",
    ) -> _Parser:
        made = within.add_parser(word, help=says, description=says, allow_abbrev=False)
        made.add_argument("--name", type=_name, help=named)
        return made

    init = commands.add_parser("init", help="make a new agent's folder", allow_abbrev=False)
    init.add_argument("--agent", required=True, metavar="NAME", help="the agent's name")
    command(commands, "login", "sign in and pair this laptop")
    machine = commands.add_parser("machine", help="pair a server", allow_abbrev=False)
    of = machine.add_subparsers(dest="of", required=True)
    says = "sign in and make a code that pairs one server"
    code = command(of, "code", says, "the server's name (default: the server names itself)")
    code.add_argument("--project", required=True, help="the project's short name or id")
    code.add_argument("--live", action="store_true", help="for live (default: test)")
    code.add_argument(
        "--run",
        action="store_true",
        help="to read, ask and give tasks, up to four copies at once "
        "(without it the server serves functions and reads nothing)",
    )
    command(of, "enroll", "pair this server with a code, which is asked for")
    doctor = command(commands, "doctor", "say the first thing that is wrong")
    doctor.add_argument("--json", action="store_true", help="every check, for a program")
    dev = command(commands, "dev", "serve a file's tools, and again when a file changes")
    dev.add_argument("file", help="your program, which calls jay.serve or runs an agent")
    call = command(commands, "call", "try a tool that this laptop serves, once")
    call.add_argument("tool", help="the tool's name")
    call.add_argument("arguments", help="a JSON object, or - to read it from standard input")
    for made in (dev, call):
        made.add_argument("--project", help="the project's short name or id")
    return top


def _run(args: argparse.Namespace) -> int:
    if args.command == "init":
        return _init.agent(args.agent)
    if args.command == "doctor":
        return _doctor.doctor(args.name, as_json=args.json)
    if args.command == "login":
        return _login.login(args.name)
    if args.command == "dev":
        return _dev.dev(args.file, args.name, args.project)
    if args.command == "call":
        return _dev.call(args.tool, args.arguments, args.name, args.project)
    if args.of == "code":
        return _machine.code(args.project, live=args.live, run=args.run, name=args.name)
    return _machine.enroll(args.name)


def main(argv: list[str] | None = None) -> int:
    try:
        try:
            return _run(_parser().parse_args(argv))
        finally:
            if sys.stdout is not None:
                _flush()  # here, where a reader that has gone can still be heard
    except BrokenPipeError:  # `| head`: whoever read has what they wanted
        # or Python says it again when it flushes at its end
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except KeyboardInterrupt:
        print("jay: interrupted", file=sys.stderr)
        return 130
    except JayError as no:
        return _end(1, str(no))
    except SignInError as no:
        said = _SIGN_IN[no.code]
        if no.detail:
            said = "no answer from the sign-in server" if no.code == "timeout" else said
            said += f" ({no.detail})"
        return _end(1, said)
    except (Usage, _keys.KeyFileError, _keys.MissingExtra) as wrong:
        return _end(2, str(wrong))
    except OSError as failure:
        return _end(2, f"it could not be done ({type(failure).__name__})")


def _flush() -> None:
    try:
        sys.stdout.flush()
    except OSError as failure:
        if sys.platform == "win32" and failure.errno == errno.EINVAL:  # its word for the same
            raise BrokenPipeError from None
        raise


def _end(status: int, said: str) -> int:
    print(f"jay: {said}", file=sys.stderr)
    return status
