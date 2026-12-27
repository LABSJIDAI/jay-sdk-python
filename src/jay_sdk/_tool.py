"""A typed Python function as a tool that Jay can offer to its agent.

Jay holds the same limits, reads the same shapes and computes the digest; what is refused here
is what the package can know at import.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import inspect
import json
import re
import unicodedata
from collections.abc import Callable, Sequence
from typing import Annotated, Any, Generic, Literal, ParamSpec, TypeVar, get_args, get_origin

from ._errors import JayError, ToolError
from ._model import read_once
from ._shapes import Rows, ToolContext, hint_of, shape_of
from ._values import Shape, Wrong, at, record
from ._worked import unmarked

NAME = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
MAX_NAME = 38  # so that `<project>__<tool>` is 64
MAX_DESCRIPTION = 400
MAX_TITLE = 80
# a line's end, and signs that draw nothing and are no control character (Jay's list)
_UNSEEN = re.compile(
    "[\u2028\u2029\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f"
    "\uffa0\U000e0100-\U000e01ef]"
)
MAX_SHAPE = 4096
MAX_SECONDS = 60
MAX_AT_ONCE = 4
MAX_RESULT = 65536
KINDS = ("personal", "salary", "cost_margin", "price")
TAKEN = ("data", "ask_person", "forecast", "queries", "result")  # Jay's own

_P = ParamSpec("_P")
_R = TypeVar("_R")


def title_of(title: object, refuse: Callable[[str, str], Exception]) -> str:
    """A tool's or an agent's name for people, as Jay keeps it."""
    if not isinstance(title, str):
        raise refuse("words_missing", "its title is the name people read: give text")
    title = unicodedata.normalize("NFC", title).strip()
    if any(unicodedata.category(c)[0] == "C" for c in title) or _UNSEEN.search(title):
        raise refuse("words_refused", "its title is one line, with no sign that draws nothing")
    if not any(c.isalnum() for c in title):
        raise refuse("words_missing", "its title has no letter or digit")
    if len(title) > MAX_TITLE:
        raise refuse("too_long", f"its title is over {MAX_TITLE} characters")
    return title


class Tool(Generic[_P, _R]):
    """What `@tool` makes of a function. Called as before, it is the function."""

    def __init__(
        self,
        function: Callable[_P, _R],
        effect: str | None,
        returns: Sequence[str] | None,
        name: str | None,
        seconds: int,
        at_once: int,
        title: str | None = None,
    ) -> None:
        functools.update_wrapper(self, function)
        name = name or getattr(function, "__name__", "")
        self.name = name
        self._function = function

        def refuse(code: str, words: str) -> JayError:
            return JayError(f"tool {name!r}: {words}", code)

        if effect is None:
            raise refuse("effect_missing", 'say its effect: @tool(effect="read", ...)')
        if effect != "read":
            raise refuse("effect_refused", 'effect can only be "read": a tool writes nothing')
        if returns is None:
            raise refuse(
                "returns_missing",
                f"say what it returns: returns=() for none, or of {', '.join(KINDS)}",
            )
        if not isinstance(returns, (tuple, list)) or any(kind not in KINDS for kind in returns):
            raise refuse("unknown_kind", f"returns is a tuple of {', '.join(KINDS)}")
        if name in TAKEN:
            raise refuse("name_taken", "this name is Jay's own")
        if len(name) > MAX_NAME or not NAME.fullmatch(name):
            raise refuse(
                "name_refused",
                f"a name is {NAME.pattern}, {MAX_NAME} characters at most",
            )
        for word, said, most in (
            ("seconds", seconds, MAX_SECONDS),
            ("at_once", at_once, MAX_AT_ONCE),
        ):
            if type(said) is not int or not 1 <= said <= most:
                raise refuse("too_large", f"{word} is a whole number from 1 to {most}")
        first = re.split(r"\n\s*\n", inspect.getdoc(function) or "")[0]
        description = " ".join(first.split())
        if not description:
            raise refuse("words_missing", "its description is its docstring: say what it does")
        if len(unicodedata.normalize("NFC", description)) > MAX_DESCRIPTION:  # as Jay counts
            raise refuse("too_long", f"its description is over {MAX_DESCRIPTION} characters")

        if title is not None:
            title = title_of(title, refuse)
        self.title = title

        parameters: dict[str, Shape] = {}
        required: list[str] = []
        defaults: dict[str, Any] = {}
        self.rows: list[str] = []
        self.once: list[str] = []  # parameters whose value is read only once
        self._defaults: dict[str, Any] = {}
        self._context: list[str] = []
        signature = inspect.signature(function)
        for key, parameter in signature.parameters.items():
            try:
                if parameter.kind not in (
                    parameter.POSITIONAL_OR_KEYWORD,
                    parameter.KEYWORD_ONLY,
                ):
                    raise TypeError("it cannot be given by its name")
                if parameter.annotation is parameter.empty:
                    raise TypeError("it has no annotation")
                hint = hint_of(function, parameter.annotation)
                bare = get_args(hint)[0] if get_origin(hint) is Annotated else hint
                if bare is ToolContext:
                    self._context.append(key)
                    continue
                if bare is Rows:
                    if parameter.default is not parameter.empty:
                        raise TypeError("rows have no default")
                    self.rows.append(key)
                    continue
                shape = parameters[key] = shape_of(hint, "validation")
                if read_once(hint):
                    self.once.append(key)
                if parameter.default is parameter.empty:
                    required.append(key)
                else:
                    # a default of another type, such as `x: str = None`, is refused here
                    defaults[key] = shape.dump(parameter.default)
                    copy.deepcopy(parameter.default)  # each call gets a copy of its own
                    self._defaults[key] = parameter.default
            except Exception as error:
                raise refuse("shape_refused", f"parameter {key}: {error}") from None
        try:
            if signature.return_annotation is signature.empty:
                raise TypeError("say what it returns, with ->")
            self._result = shape_of(hint_of(function, signature.return_annotation), "serialization")
        except Exception as error:
            raise refuse("shape_refused", f"return: {error}") from None

        self._arguments = record(parameters, required, dict, dict)
        takes, gives = unmarked(self._arguments.schema), unmarked(self._result.schema)
        for key, default in defaults.items():
            takes["properties"][key] = {**takes["properties"][key], "default": default}
        for field, schema in (("input_schema", takes), ("output_schema", gives)):
            if len(_json(schema)) > MAX_SHAPE:
                raise refuse("too_large", f"{field} is over {MAX_SHAPE} bytes")
        self._definition = {
            "name": name,
            "description": description,
            "input_schema": takes,
            "output_schema": gives,
            "effect": effect,
            "returns": list(returns),
            "seconds": seconds,
            "at_once": at_once,
            "rows": self.rows,
            **({"title": title} if title is not None else {}),  # no part of the version
        }

    def __call__(self, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        return self._function(*args, **kwargs)

    def check(self, arguments: dict[str, Any]) -> None:
        """Raises `Wrong` where the arguments are not the tool's."""
        self._arguments.load(arguments)

    def load(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """What the function is given for `arguments`, its own defaults too, each a fresh copy.
        Raises `Wrong` where the arguments are not the tool's.
        """
        given: dict[str, Any] = self._arguments.load(arguments)
        for key, default in self._defaults.items():
            if key not in given:
                given[key] = copy.deepcopy(default)
        return given

    def around(self, make: Callable[[Callable[..., Any]], Callable[..., Any]]) -> Tool[..., Any]:
        """This tool with `make` of its function in the function's place."""
        made: Tool[..., Any] = copy.copy(self)
        made._function = make(self._function)
        return made

    def definition(self) -> dict[str, Any]:
        """What Jay is told of the tool."""
        made: dict[str, Any] = json.loads(_json(self._definition))
        return made

    def call(
        self,
        arguments: dict[str, Any],
        rows: dict[str, Any],
        context: ToolContext | None = None,
        given: dict[str, Any] | None = None,
    ) -> object:
        """Run the function on what Jay sent; what it returns, as Jay takes it. `given` is
        what `load` made of `arguments`, where the caller has it already.

        `ToolError` holds words for Jay: the arguments are not the tool's, the result is too
        large, or the function said so. Anything else is the company's own fault and stays here.

        An `async def` is run with `asyncio.run`, which a running loop refuses: `serve` calls
        this from a thread of its own.
        """
        try:
            given = self.load(arguments) if given is None else dict(given)
        except Wrong as wrong:
            raise ToolError(f"arguments: {wrong}") from None
        if set(rows) != set(self.rows) or not all(
            isinstance(one, list) and all(isinstance(row, dict) for row in one)
            for one in rows.values()
        ):
            raise ToolError(f"rows are wanted for: {', '.join(self.rows) or 'nothing'}")
        given.update({key: Rows(one) for key, one in rows.items()})
        given.update(dict.fromkeys(self._context, context))
        function: Callable[..., Any] = self._function
        result = function(**given)
        if inspect.iscoroutine(result):
            result = asyncio.run(result)
        try:
            out: object = at("result", self._result.dump, result)
        except Wrong as wrong:
            raise TypeError(
                f"tool {self.name!r} returned what it did not declare: {wrong}"
            ) from None
        if len(_json(out)) > MAX_RESULT:
            raise ToolError("The result is over 64 KB: ask for less, or for a page of it")
        return out


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def tool(
    *,
    effect: Literal["read"] | None = None,
    returns: Sequence[str] | None = None,
    name: str | None = None,
    seconds: int = 20,
    at_once: int = 1,
    title: str | None = None,
) -> Callable[[Callable[_P, _R]], Tool[_P, _R]]:
    """Make a typed function a tool. `effect` and `returns` must be said.

    `returns` names the marked kinds in the result: personal, salary, cost_margin, price,
    or `()` for none. The description is the docstring's first paragraph. `at_once` is how many
    of its calls may run at the same time. `title` is the name people read in Jay, one line of
    80 characters at most; without it they read the name, its underscores as spaces.
    """

    def made(function: Callable[_P, _R]) -> Tool[_P, _R]:
        return Tool(function, effect, returns, name, seconds, at_once, title)

    return made
