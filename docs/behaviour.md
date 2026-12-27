# How it behaves

`jay.track` reports a run of your program to Jay: the example is under
[Report a run](../README.md#report-a-run).

## What happens

- Entering the block reports the start. Leaving it reports the end: `succeeded`, or
  `failed` if an exception or a non-zero `sys.exit` leaves it. Your exception goes on
  as it was. Put the block round the whole work, not inside a generator someone may leave
  half-way: that run is told as `failed`.
- If Jay asks the program to stop, `track` raises `Stopped` and the block does not run.
  Let it end the program.
- A report's stop is heard **at the start only**: a run already going is not interrupted. A
  `query`, `ask` or task inside the block is a call of its own, and raises `Stopped` when Jay
  refuses it because the company has stopped its programs.
- Entering the block and leaving it wait for Jay at most `timeout` seconds each (2 by
  default), and at most half a second more if the state folder is slow. When Jay says stop,
  entering also sends the run's end, so it can take about twice as long.
- A run's own report that does not get through is a warning on the logger `jay_sdk`, one for
  each cause in a run. One that waited and still cannot go waits on with nothing said, until
  Jay takes it or refuses it for good, or it is given up.
- `Jay(strict=True)` raises `JayError` for a report that Jay refuses (a 4xx, but not 429,
  which only says that Jay is busy) and for an
  answer that means something is set up wrong (a redirect, a 200 that cannot be read),
  which helps while setting up; at the start that means the work does not run.
- A time limit or Ctrl-C of your own that lands while `track` waits for Jay reaches your
  program as it is.
- With or without `strict`, Jay being down (no answer, or any status of 500 and above)
  never stops your work.
- The calls block. In an `asyncio` program they hold the event loop while they wait.
- A read or a list of queries that Jay answers `busy` is asked again, as Jay says, for up to a
  minute and a half; then it raises `Busy`.

## While Jay is away

The package keeps two things in a folder on your machine.

- **Reports that did not get through.** A later run of the same program sends them, oldest
  first, after its own, at most 10 a run and only within the time its own end may take. The
  rest goes with later runs. At most 200 are kept, for seven days. One that Jay itself refuses
  for good is dropped with a warning, and so is one given up for its age or the 200 (one
  warning a run, with how many); what a proxy or an error page turned away waits.
- **A stop.** When Jay has said stop, `track` raises `Stopped` also while Jay gives no answer,
  and says when that answer was. It holds without a time limit. It is cleared by a go-on from
  Jay, or by Jay's answer that the key was revoked or has ended, that the program is gone, that
  the SDK is switched off for the company, that the run has already ended, or that the start is
  too old. To clear it by hand, delete the folder; the reports waiting there go with it.

The folder is `state_dir`, else `JAY_STATE_DIR`, else `~/.local/state/jay`
(`%LOCALAPPDATA%\Jay` on Windows). The folders and files the package makes in it are readable by
your user only (a state folder you made yourself keeps its mode), and hold what a report holds and the program's name, never the key. A link in its place is not followed.
The folder must be on a local disk: one that takes longer than half a second to answer does
not hold a stop. If your machine or container starts empty each time, point it at a folder that
is kept. If it cannot be used you get one warning, your work goes on, and nothing is kept:
neither reports nor a stop.

**Changing the key** or Jay's address starts afresh. What was waiting under the old key (at
most the reports of the time Jay was away) is not sent, and a stop is heard again only when
Jay next answers.

## What Jay sees

Everything the package sends. There is nothing besides this: no usage figures, no system or
Python version, no log.

| What leaves | When | How to leave it out |
| --- | --- | --- |
| The package's version (in `User-Agent`) and, as with any server, the address the call came from | Every call | No |
| The report key, or a ten-minute token, as proof | Every report, and every call of a paired machine but the one that asks for that token. The two calls of a signed-in person that pair or make a code carry the sign-in's token; asking where to sign in and `jay machine enroll` carry none | No |
| The project's name or id | With reads, questions, tasks, what a server declares and serves, and `jay call`, where one was given. Not with reports, signing in, pairing, `me`, getting a token or `leave` | Give no `project=` and no `JAY_PROJECT` |
| The program's name, the run's id, the time it started | A run starts (`track`) | Not without leaving out `track`; the id is random unless you give `run_id=` |
| How it ended (`succeeded`, `failed`, `stopped`), when it started and ended; no text of an error | A run ends. A report that did not get through is sent by a later run | As above |
| Your note and your cost | With the end | Do not call `run.note` or `run.cost` |
| Client id, scope, this machine's callback port and one-time values, to the sign-in server; your browser sends it what a browser sends | `jay login`, `jay machine code` | Not used by reports; a server is paired with a code |
| The two tokens of your sign-in (they say who you are: what the sign-in server puts in them, such as your e-mail) | `jay login`, `jay machine code` | No |
| The pairing's public key and its name: **the machine's host name** unless you give `--name` | `jay login`, `jay machine enroll` | `--name` |
| The project, `test` or `live`, whether the server reads or serves, and a name if you give one | `jay machine code` | The name: leave out `--name` |
| The code, typed on the server | `jay machine enroll` | No |
| A signed proof (the machine's id, the audience Jay gave at pairing, the time, a random id) and a random id of the running program | Before a paired machine's calls | No |
| A goodbye that gives the machine's place back (`leave`), with the token and nothing else | When a program that used a pairing ends, and when `serve` returns | No |
| The query's key, the system's name, your parameter values and where the next page begins | `jay.query`. `jay.queries()` sends none | No |
| Your question and its key (random unless you give `key=`); then the run's id, how long to wait and how far you have read, and if you cancel | `jay.ask` | Put no more in the question than it needs |
| Of each tool: name, title, the docstring's first paragraph, the types of parameters and result (field names, `Annotated` words, `Literal` and `Enum` values, **default values**), what it declares (`effect`, `returns`, limits) | `serve`, `jay dev` | Keep out of docstrings, types and defaults what Jay should not have; `title` may be left out |
| The shapes of parameters and results as JSON Schema (types, property names, which are required, default values, `Literal` and `Enum` values, shapes of items and maps: `type`, `properties`, `required`, `default`, `enum`, `items`, `additionalProperties`, `anyOf`, `format`), with their descriptions: `Annotated` words, `Field(description=)` and a model class's docstring (all of it) | With each tool and agent | As above |
| Of each agent: slug, title, description, **the instructions in full, each skill's name, description and full text**, `done_when` lines, the abilities and roles named, the shapes of its result, each check's name and docstring's first paragraph, the names of its hooks, limits, model, effort, and what it declares; of each of its functions, what the row above says of a tool | `serve`, `jay dev`, and on a laptop a task given to the agent | Leave out what is optional; keep secrets and customer data out of the texts |
| How many calls the server can take, and the ids of those it holds | While it serves | No |
| **A function's whole result**; the words of a `ToolError` or a `TryAgain`; for an argument that does not fit, its name and why. Of any other error: only that it failed | After a call or a check of a result | Return only what Jay should have |
| The tool's name and the values you typed | `jay call` | No |
| **The task's words**, the agent's name, the task's key, a conversation's id | `jay.agents.run`, a conversation | No |
| Your answer to a question (a choice or words), a line said to a task, a stop, which file in which format and language, which conversation to erase; the task's id while you wait or read its events or transcript | As you call them | Do not call them |

`jay doctor` and `jay machine` commands send what the rows above say of signing in, pairing and
proof, and ask who is calling. `FakeJay` and `jay init` send nothing. A proxy of your
environment or system is used for these calls.

## What Jay can make your machine do

`track`, `query` and `ask` call Jay and take its answer: nothing of yours is run for Jay.

While `serve` or `jay dev` runs, and while a task is followed on a laptop that was given the
`Agent` itself, the machine asks Jay for work and runs what Jay sends: a call of a function, or
a check of a result, with the hooks of that agent round a call.

- **Which functions.** Only the functions and checks that this process serves, in the version
  it declared. Anything else is answered `not_run`.
- **With which arguments.** They are held to the declared types first; what does not fit is
  refused and the function does not run. Within those types the values are Jay's to choose, and
  a model has often chosen them: check in the function what matters.
- **Who can start one.** A person who may use the tool, by asking Jay; a task of the agent,
  given by a person or a program; you, with `jay call`. In `test` only your own tries reach
  your laptop.
- **What stops it.** Ctrl-C, SIGTERM or `jay.stop()`: no new call is taken and those begun are
  finished. In Jay the company's owner can stop its programs or close the machine, and calls
  end there. A function that is already running is not interrupted.
- **What it may do meanwhile.** Your code runs with the rights of the user who started the
  process, and the package does not confine it. Start a server as a user of its own, with only
  the files and accounts the functions need.

## What Jay cannot see

Your code, your own data, what your program prints, or anything between the start and the
end of a tracked run. Of your own texts Jay gets what the table above names and no more: among
them docstrings, a model class's field descriptions, instructions and skills, default values,
your note, a task's words and, of errors, only the words of a `ToolError` or a `TryAgain`. With
`track` alone it cannot stop or reach your program: it can only answer "do not start" when the
program asks.

A note is for people. Put no customer data in it.

## Test it with no Jay

`FakeJay` is a `Jay` with no key, no network and nothing on disk. Here `night_invoices.py`
is the program of [Report a run](../README.md#report-a-run). Save the test beside it as
`test_night_invoices.py`, then `pip install pytest` and run `pytest`.

```python
from jay_sdk.testing import FakeJay
from night_invoices import main  # your program


def test_the_run_is_reported() -> None:
    jay = FakeJay()
    main(jay)
    [seen] = jay.runs
    assert (seen.outcome, seen.note) == ("succeeded", "invoices sent")
```

Reads answer with what you write: `FakeJay(answers={"open_orders": [{"number": "A-1"}]})`
gives those rows for that query, and `jay.reads` holds what was asked. With `part=["open_orders"]` the result is not
whole (`rows()` raises `NotWhole`), with `sample=["open_orders"]` its rows are made up.

For `ask`, say what it gives:
`jay.answers("How many are late?", "Two are late.", rows=[{"number": "A-1"}], outcome="answered")`.
A question nobody gave raises. `outcome` is `answered`, or one that raises when the words are read: `unverified`
(`UnverifiedAnswer`), `no_evidence` (`NoEvidence`), `approval_required` (`ApprovalRequired`), `refused`
(`ClosedKinds`), `failed` or `cancelled` (`RunFailed`). `unverified_answer` gives the words of the first two too.

`FakeJay(stopped=["finance__night-invoices"])` raises `Stopped` for that program, so you can
see that yours ends then without doing its work.
