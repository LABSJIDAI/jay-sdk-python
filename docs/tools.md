# Tools: your functions, at Jay's call

A tool is a function of yours that Jay may call while it answers a colleague. It runs on your
server, which only calls out to Jay. A tool reads and writes nothing. Its description is its
docstring; `effect` and `returns` must be said (`returns` names the marked kinds in the result:
`personal`, `salary`, `cost_margin`, `price`, or `()` for none).

What your function is given, the model writes from the whole chat and your company's own definitions, not from the
question alone: what a record read earlier holds may be among it once the tool's first approval has opened records.
Cost and price go only if the owner ticks them; marked personal data and salaries do not go.

`returns` asks nothing of the owner beyond the yes to the tool: the result goes to the model that answers the person
who asked. A later call in that chat to another project's tool is refused where that project may not receive a kind
the result holds (personal data and salaries: never).

## Types

For the parameters and the result of a tool, and of an agent's functions and result.

| In Python | As Jay sends and gets it |
| --- | --- |
| `str`, `int`, `bool`, `float` | the same |
| `Decimal` | text: `"12.50"` |
| `date` | text: `"2026-01-31"` |
| `datetime` | text: `"2026-01-31T10:00:00"`, with `Z` or `+03:00` where it has a zone |
| `Literal[...]`, an `Enum` | one of the values, all texts or all numbers |
| `list[X]`, `dict[str, X]` | a list, an object |
| a dataclass, `TypedDict` or pydantic class | an object, by field |
| `X \| None` | as `X`, or `null` |
| `Rows`, `ToolContext` (parameters only) | [below](#what-a-tool-may-do) |

`Annotated[X, "words"]` says what a value is. An agent's `output=` is a dataclass, `TypedDict` or pydantic class.

`FakeJay().call` takes each argument as the second column has it (`day="2026-01-31"`, not a `date`) and returns the
result that way. The rows of a `Rows` parameter it hands on as you write them: dicts by column, with a `Decimal` and a
`date` where Jay would give one.

## The first one

1. Install with the `cli` extra and `jay login` ([Install](../README.md#install)).
2. Copy [`examples/line_status_tool/tools.py`](../examples/line_status_tool/README.md) and make it read your own
   system. Its test needs no Jay.
3. On your laptop: `jay dev tools.py` in one terminal, `jay call line_status '{"line": "L1"}'` in another. This is
   `test`: no approval is asked, and only your own tries reach your laptop.
4. For colleagues: pair a server with `--live` ([Pair a server](pairing.md#pair-a-server)) and run
   `python tools.py` there.
5. The company's owner approves the tool in Jay ("The company’s tools", the tool's page,
   "Approve") and says who may use it ("Who can use it?"; at first the owner and the admins).

## What a tool may do

It reads and answers. It writes, sends and changes nothing: `effect` can only be `read`. Keep it that way in the
function too, with a key or a database user that can only read: Jay cannot check your code.

Asked for a tool that opens, changes or sends something? This package has no way to do that: do not put it in a
function. A tool may answer with the filled-in values, for a person to enter.

| Limit | |
| --- | --- |
| Name | words of `a` to `z` and digits joined by one `_`, a letter first, 38 characters; not `data`, `ask_person`, `forecast`, `queries` or `result` |
| `@tool(title=...)`, may be left out | 80 characters, one line: the name people read in Jay; without it, the name with spaces |
| Docstring's first paragraph | 400 characters; it is what Jay reads to choose the tool |
| Parameters and result types | 4096 bytes of JSON Schema each |
| Arguments of a call, result | 4 KB, 64 KB |
| What Jay reads of a result | 20,000 characters |
| In a project, in one answer | 20 tools, 8 calls |
| A machine | 10 declarations a minute, 4 calls at once |

A longer **list** is cut at whole rows. Anything else that is longer (a dataclass, a dict, a text, or a list whose first
row alone is over it) is not read at all: give back a list of records. Of a cut list the model reads the first rows
alone and is told so: where every row matters, give back groups (a total per van, not a record per delivery).

A `live` server's first declaration settles the name people read in Jay; the company can change it there afterwards.

A function with a `Rows` parameter gets a whole set in a chat too: one a query of that answer read, or a list another
tool returned in it, never one of an earlier answer. A returned list is kept as a set up to 10,000 records, 100
different names, 200,000 values, and 400,000 values over an answer's sets. A set with a masked or cut value is
refused, with the column's name. So is a set with personal data or salaries in it: name in the docstring the columns
your function needs, so that Jay reads those alone.

## A tool that calls a service

The key comes from the environment of the server. `timeout` bounds each wait on the service, not the whole call: keep
it under the tool's `seconds`.

```python
import json
import os
from decimal import Decimal
from urllib.request import Request, urlopen

from jay_sdk import Jay, ToolError, tool


@tool(effect="read", returns=("price",), seconds=15)
def parcel_price(kilos: Decimal) -> Decimal:
    """Price of sending a parcel of that many kilos."""
    asked = Request(f"{os.environ['CARRIER_URL']}/price?kg={kilos}")
    # "unredirected": the key is not sent on where the service redirects
    asked.add_unredirected_header("Authorization", f"Bearer {os.environ['CARRIER_KEY']}")
    try:
        with urlopen(asked, timeout=10) as answer:
            return Decimal(str(json.load(answer, parse_float=Decimal)["price"]))
    except OSError:  # no answer, a refusal, too slow
        raise ToolError("The carrier does not answer; try again later") from None


if __name__ == "__main__":
    Jay().serve(tools=[parcel_price])
```

## Versions and the owner's yes

The name, description, parameter and result types, `effect`, `returns`, `seconds`, `at_once` and `rows` make a
version. Change one of them and it is a new version that waits for the owner; the same declaration again asks nothing.
The function's body and the title are no part of it: what the owner approved is what you said of the tool, so say it truly.

Jay offers a colleague only an approved version that a `live` server is serving. While the new one waits, the old one
stays offered for as long as a server still runs it. Replace your only server and the tool is not offered until the yes.

A call may be refused though the tool is offered: its project is closed to a kind of data that the chat has read, or
another project's result would go to it, a consulting firm has worked on it and the owner has not allowed that.

## Try it on the live server

"Try" ("Dene") on the tool's page runs one version on your `live` server, once, with the values typed there, by the owner or a
key user who may use the tool. It takes one of the tool's `at_once` places meanwhile, is kept as a call, and its answer
goes to that browser alone. A function with `Rows` cannot be tried.

## `serve`

[Pair the machine](pairing.md) first. `serve` tells Jay what the tools are and then runs them
as Jay asks. A new or changed tool waits until the company's owner approves it; `serve` says which.
It blocks until SIGTERM, Ctrl-C or `jay.stop()`, then takes no new call, finishes those it has
and gives its place back.

- At most four calls run at once, each in a thread of its own, so a function that shares
  something guards it; of one function one at a time, over all your servers of an environment, unless it says
  `@tool(at_once=...)` (4 at most). A call has 20 seconds (`@tool(seconds=...)`, 1 to 60).
- A call over `at_once` waits in Jay for a free place. Its seconds run from when it was asked, so it may get less of
  them, or none, and Jay then answers without it. `FakeJay` does not hold `at_once`.
- An `async def` is cancelled at its time. An ordinary function cannot be ended: it keeps its
  place until it returns. When all four places are held like that for a minute more, `serve`
  raises and the program ends; let your service manager start it again.
- **A tool may run twice for one question:** when the machine that took the call goes silent, another may get it, and
  a chat that is taken up again asks again. A read that changes nothing is safe to run twice. Do not count, mark as
  read or write a file that something acts on inside one.
- `ToolError("...")` sends its words to Jay, 500 characters: Jay reads them and answers the colleague in its own
  words, so write what is wrong and what to do. Of any other error Jay hears only
  that the tool failed; your log (logger `jay_sdk`) has the error's class and line, not its text.
- A parameter of type `Rows` gets a whole set from Jay (the example in [Agents](agents.md)),
  and one of type `ToolContext` is told of the call.
- A server paired for `serve` runs one copy (a program that begins tasks there needs a second
  pairing: [Pair a server](pairing.md#pair-a-server)). While Jay is away, `serve` asks again
  until it is back.
- While the company has stopped its programs, its licence has ended or this package is switched
  off for it, `serve` stays, says so once and asks once a minute. Where a person has to act on
  this machine (it or the project was closed), `serve` ends with the error.

While you write them, on your laptop after `jay login`:

```sh
jay dev tools.py                            # serves, and again when a .py file beside it changes
jay call line_status '{"line": "L1"}'       # runs your laptop's version once, through Jay
```

`jay call` takes `-` in place of the JSON and reads it from standard input, so that the values
stay out of the shell's history. With several projects add `--project`. In a test,
`FakeJay().call(line_status, line="L1")` runs the function with no Jay.

## As a service

`serve` stops on SIGTERM or Ctrl-C: it takes no new call and waits for those it has. Give the service manager longer
to stop it than a call may take and be told: **90 seconds** is enough for any tool.

Run it as the user that enrolled the server, with the same `JAY_STATE_DIR` (and `JAY_BASE_URL`, if you enrolled with one). A systemd unit's
part that matters:

```ini
[Service]
User=jaytools
ExecStart=/opt/tools/.venv/bin/python /opt/tools/tools.py
Restart=always
RestartSec=10
TimeoutStopSec=90
```

In a container, start Python directly (`CMD ["python", "tools.py"]`, no shell in front, so the signal reaches it),
keep `JAY_STATE_DIR` on a volume, and stop it with `docker stop -t 90` (Compose: `stop_grace_period: 90s`). The
container has not been tried.

On Windows, stop it with Ctrl-C or `jay.stop()`: a process that is ended from outside there does not finish its calls.
The package's tests run on Windows; serving as a Windows service has not been tried.

## What Jay keeps, and who sees it

- Your server is sent the arguments, the call's and the run's ids, the environment and an id that says nothing else of
  the person who asks. Your result, with the personal data it declares, goes to the model that answers the question, at the company's
  model provider.
- The full arguments, the result and the words of a `ToolError` are deleted when Jay has taken them, at the latest a
  minute after the call's time. The record of the call (times, sizes, how it ended) stays 30 days.
- The chat keeps the tool's name, what it was asked (the first 120 characters), how it ended, how long it took, how
  many rows left and which figures of the answer came from it, until the chat is deleted.
- The company's history keeps one line for every call (who asked, tool, version, server, run, how it ended, the kinds
  of data), longer than the 30 days.
- The colleague sees that the tool was asked, and under the answer that its figures came from the tool and that Jay did
  not check them. Only those who may use the tool can open such an answer.
