"""A company's own looks around its own functions: `@agent.before_tool`, `after_tool`,
`on_error`, one of each.
"""

from __future__ import annotations

import copy
import functools
import inspect
import logging
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from ._errors import JayError
from ._track import _say
from ._values import Wrong

_Before = TypeVar("_Before", bound=Callable[[str, Mapping[str, Any]], None])
_After = TypeVar("_After", bound=Callable[[str, Mapping[str, Any], Any], None])
_OnError = TypeVar("_OnError", bound=Callable[[str, Mapping[str, Any], BaseException], None])


def _answers_later(function: Any) -> bool:
    """Whether calling it would return without its body having run."""
    while isinstance(function, functools.partial):
        function = function.func
    function = inspect.unwrap(function)
    if inspect.isclass(function):
        return True
    if not inspect.isroutine(function):  # an object: what calling it runs
        function = inspect.unwrap(type(function).__call__)
    return (
        inspect.iscoroutinefunction(function)
        or inspect.isgeneratorfunction(function)
        or inspect.isasyncgenfunction(function)
    )


def own_copy(tool: str, loaded: dict[str, Any]) -> dict[str, Any]:
    """The hooks' copy of a call's arguments, of the same types. `Wrong` for one that cannot be
    copied, such as a value that is read only once: it would be used up before the function
    had it.
    """
    made = {}
    for name, value in loaded.items():
        try:
            made[name] = copy.deepcopy(value)
        except Exception:
            said = "jay: %s: parameter %s cannot be copied for the agent's hooks"
            _say(logging.WARNING, said, tool, name)  # no value, and no error's words
            words = "it cannot be copied for the agent's hooks; a value read only once is list[...]"
            raise Wrong(words, name) from None
    return made


class Hooked:
    """The hooks of an `Agent`."""

    _hooks: dict[str, Callable[..., object]]

    def _no(self, field: str, code: str, words: str) -> JayError:
        raise NotImplementedError

    def before_tool(self, function: _Before) -> _Before:
        """The company's own look before one of its functions runs for this agent:
        `(name, arguments)`, a copy of the values the function will get, with the same names and
        types, its defaults too: a change reaches nothing. A `SecretStr` may be opened and must
        not be printed. A call with an argument that cannot be copied is not run.
        `ToolError("...")` refuses, with words for the agent; any other error holds the call
        too.
        """
        self._hook("before_tool", function, 2)
        return function

    def after_tool(self, function: _After) -> _After:
        """`(name, arguments, result)`, after a function ran. It changes nothing. Jay is told
        the result first, so the next call may begin before this is done.
        """
        self._hook("after_tool", function, 3)
        return function

    def on_error(self, function: _OnError) -> _OnError:
        """`(name, arguments, error)`, when a function raised. It changes nothing. Jay is told
        of the failure first, so the next call may begin before this is done.
        """
        self._hook("on_error", function, 3)
        return function

    def _hook(self, kind: str, function: Callable[..., object], takes: int) -> None:
        def no(words: str) -> JayError:
            return self._no("hooks", "shape_refused", f"{kind}: {words}")

        if kind in self._hooks:
            raise no("there is one already")
        try:
            inspect.signature(function).bind(*range(takes))
            later = _answers_later(function)
        except Exception:
            raise no(f"a function of {takes} arguments") from None
        if later:
            raise no("a plain function, neither async nor a generator")
        self._hooks[kind] = function
        if len(self._hooks) > 1:  # said once
            return
        for tool in getattr(self, "tools", ()):
            for name in tool.once:
                said = "jay: %s: parameter %s is read only once (say list[...]): a call that "
                said += "gives it is not run where the agent has hooks"
                _say(logging.WARNING, said, tool.name, name)
