# jay-sdk

Build agents on your company's Jay with your own functions, checks and hooks: the agent thinks
in Jay, on the company's own data and under its owner's rules, and your functions run on your
own machines. The same package makes tools that Jay calls when a colleague asks in the chat,
programs that read the company's data and ask questions, and automations that report their runs.

Jay is an AI agent for companies, made by Jidai Labs. This package connects your programs to
your company's Jay: it does nothing without one.

```python
from dataclasses import dataclass
from decimal import Decimal

from jay_sdk import Agent, Jay, Worked, tool


@tool(effect="read", returns=())
def line_hours(line: str) -> Decimal:
    """Free hours of a line next week."""
    return Decimal("31.5")  # your own system


@dataclass
class Free:
    hours: Worked[Decimal]  # the agent words it itself; Jay shows it as worked out


planner = Agent(
    "free-hours",
    description="Says how many hours a line has free.",  # the owner reads it
    instructions="Look up the free hours of the line you are asked about.",
    tools=[line_hours],
    output=Free,
)

if __name__ == "__main__":
    run = Jay().agents.run(planner, "How many hours has line L1 free next week?")
    print(run.output)
```

On a developer's laptop, after `jay login`, this process serves `line_hours` while the task
runs:
[Give one a task](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/agents.md#give-one-a-task).

## Install

Python 3.10 or newer. Reporting a run needs no dependency; reading, tools and agents need the
`cli` extra, on a server too.

```sh
pip install jay-sdk
pip install "jay-sdk[cli]"   # laptops, servers: `jay`, reading, tools, agents
```

On an Intel Mac, and on Windows on ARM with Python 3.10, the newest releases of
`cryptography` have no ready-made file. Use
`pip install --only-binary cryptography "jay-sdk[cli]"`.

## Try it without Jay

No Jay and no key are needed to write and test a program: `FakeJay` stands in for Jay
([Test it with no Jay](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/behaviour.md#test-it-with-no-jay)),
and `jay init --agent demo` (with the `cli` extra) writes an agent with a trial, which
`python -m pytest trials` runs inside `demo` (`pip install pytest`).

From a clone, with [uv](https://docs.astral.sh/uv/): `uv sync`, `uv run jay init --agent demo`,
`cd demo`, `uv run python -m pytest trials`.

## An agent

Jay does the thinking; you declare what it is for, what it may use and how its result looks.
More in [Agents](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/agents.md).

```python
from dataclasses import dataclass
from decimal import Decimal

from jay_sdk import Agent, Jay, Worked
from jay_sdk.abilities import data


@dataclass
class Late:
    orders: int  # a number a read holds
    days: Worked[Decimal]  # the agent adds it up


clerk = Agent(
    "late-orders",
    description="Says how many orders are late.",  # the owner reads it
    instructions="Ask `data` how many orders are late, and add up their days of delay.",
    tools=[data],
    output=Late,
)

if __name__ == "__main__":
    Jay().serve(agents=[clerk])
```

Pair the machine first ([below](#pair-a-machine)); the company's owner approves the agent in
Jay. A task is then one line, `jay.agents.run(clerk, "Which orders are late?")`: see
[Give one a task](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/agents.md#give-one-a-task).

## A tool

A function of yours that Jay may call while it answers a colleague. It reads and writes
nothing. More in [Tools](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/tools.md).

```python
from dataclasses import dataclass

from jay_sdk import Jay, ToolError, tool


@dataclass
class LineStatus:
    line: str
    running: bool
    open_orders: int


@tool(effect="read", returns=())
def line_status(line: str) -> LineStatus:
    """Current state of a production line."""
    if line not in ("L1", "L2"):
        raise ToolError("No such line; the lines are L1 and L2")  # words Jay can act on
    return LineStatus(line, running=True, open_orders=2)


if __name__ == "__main__":
    Jay().serve(tools=[line_status])
```

Pair the machine first ([below](#pair-a-machine)). The company's owner approves the tool in Jay
before it is called.

## Read

Install with the `cli` extra (see Install; reading, tools and agents need it) and
sign in (reading needs a pairing and no report key):

```sh
jay login
```

Then, in your program (`open_orders` and `due_before` below stand for one of your own queries
and its parameter):

```python
from jay_sdk import Jay

jay = Jay()
for query in jay.queries():
    print(query.key, query.name["en"], [param["name"] for param in query.params])
    print(" ", query.description)

orders = jay.query("open_orders", due_before="2026-12-31")  # one of the keys printed above
for row in orders.rows():
    print(row)
```

The list is empty until the company's owner has opened reading for the project; a server paired
without `--run` is refused. A `test` server always gets made-up rows.

## Report a run

In Jay, add your program and make a report key for it. A key is for one program in one
environment (live or test). You need two things:

| What | Where it goes |
| --- | --- |
| The report key | `JAY_REPORT_KEY`, from your secret store. Never in the code. |
| The program's name, `<project>__<program>` | the first argument of `track` |

The package knows Jay's address, `https://api.labsjidai.com`; `JAY_BASE_URL` (or `base_url`) sets
another one.

Then:

```python
from jay_sdk import Jay


def send_invoices() -> None:
    """Your own work."""


def main(jay: Jay) -> None:
    with jay.track("finance__night-invoices") as run:
        send_invoices()
        run.note("invoices sent")


if __name__ == "__main__":
    main(Jay())
```

Make the `Jay` where the program starts, not at import: a test then calls `main` with its own.
A `Jay` is not pickled or copied: with `multiprocessing`, make one inside each worker process.

`run.cost(usd="0.42")` adds what a part of the run cost; calls add up. An amount that is no
number from 0 to 99999999.9999 is left out with a warning.

## Pair a machine

A laptop signs in with `jay login`. For a server, run
`jay machine code --project <project> --run` on your laptop and `jay machine enroll` on the
server, which asks for the code. The server works once the fingerprint that `enroll` prints is
typed in Jay.

A server is paired for one of two things. With `--run` it reads, asks and gives agents tasks.
Without it, it serves your functions (tools and agents) and reads nothing.

A `test` server, which is what you get without `--live`, always gets made-up rows: it stands
for nobody. A `live` one gets the company's, so a server that is to read them is paired with
`--run --live`. A laptop gets what its person may see, else
made-up rows. More in [Laptops and servers](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/pairing.md).

## Settings

`Jay(report_key=None, base_url=None, timeout=2.0, strict=False, state_dir=None, machine=None,
project=None)`. Reading, asking and serving need a pairing and no report key; `track` needs the key,
and raises before the block without one. `timeout` and `strict` are `track`'s. With several
pairings name one (`machine` or `JAY_MACHINE`); a person on several projects names one
(`project` or `JAY_PROJECT`). The address must be
https; plain http is taken for `localhost`, `127.0.0.1` and `::1` only. The proxy settings
of the environment or of the system are used, except for those three. Redirects are not followed.

`track(program, run_id=None)`: a run's id is a new UUID. Give your own only if it is new
for every run: 1 to 128 of `A-Z a-z 0-9 . _ : -`, beginning with a letter or digit.

The contracts this package speaks are in [`contract/`](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/contract/): the calls between it and
Jay, written from Jay's side and copied here. The package's tests hold it to them.

Not Python? [The HTTP calls](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/http.md), with curl, PowerShell and C#; templates for
[n8n](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/examples/track_n8n/README.md) and [Power Automate](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/examples/track_power_automate/README.md).
A small program: [late orders](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/examples/late_orders/README.md). Türkçe: [Başlangıç](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/baslangic.md).

## Access

The code is free. The Jay it connects to needs a licence from Jidai Labs for the company and the
yes of its owner in Jay. Then a developer's laptop signs in (`jay login`), a server is paired with
a one-use code, and a program that only reports its runs carries a report key made in Jay. No company yet: [labsjidai.com](https://labsjidai.com).

## Your data

- The package talks to Jay (`https://api.labsjidai.com`, or the `JAY_BASE_URL` you give it)
  and, to sign a person in, to the sign-in server that Jay names. It sends nothing anywhere else.
- What Jay is told, and what it cannot see, is listed in
  [How it behaves](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/behaviour.md#what-jay-sees).
- What a tool gives back, and what an agent reads, goes to the model that answers, at the model
  provider the company chose in Jay.
- On your machine it keeps the pairing's key and the reports that wait for Jay in one folder
  that only your user can read (on Windows your profile folder guards it). Besides it, `jay dev`
  writes a temporary file (the paths it watches) and removes it at its end, and a report you
  save lies where you said.

## Pages

| Page | What is in it |
| --- | --- |
| [Reading and asking](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/reading.md) | Queries, what a result holds, `jay.ask` |
| [Tools](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/tools.md) | How your functions run, `jay dev`, `jay call` |
| [Agents](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/agents.md) | Declaring one, giving it a task, trying it with no Jay |
| [Laptops and servers](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/pairing.md) | Signing in, pairing a server, the keys, `jay doctor` |
| [How it behaves](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/behaviour.md) | While Jay is away, what Jay sees, testing with no Jay |
| [The HTTP calls](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/http.md) | For a program that is not Python |
| [Başlangıç](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/docs/baslangic.md) | Türkçe |

## Licence

[Apache License 2.0](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/LICENSE), copyright
2026 JIDAI LABS LLC. The names "Jay" and "Jidai Labs" are not part of it:
[Names and marks](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/TRADEMARK.md).
[Security](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/SECURITY.md),
[Contributing](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/CONTRIBUTING.md),
[Changelog](https://github.com/LABSJIDAI/jay-sdk-python/blob/main/CHANGELOG.md).