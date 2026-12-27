# Reading and asking

The first read is on the [front page](../README.md#read).

## Queries

`jay.query(key, system=None, params=None, **values)` reads one approved query. A value is
text, a whole number, a `Decimal` or a `date`; a `float` is refused, as it is no exact
amount. A parameter called `system` or `params` goes in `params={...}`. Where several
systems hold the key, give `system=` the name `jay.queries()` shows.

The result has `rows()`, `whole`, `why_part`, `columns`, `read_at` (UTC), `sample` and
`version`.

- `columns` is a list of dicts, one for each column: `name`; `kind` (`text`, `money`, `count` or
  `quantity`); `type`, what the source holds (`boolean`, `integer`, `decimal`, `float`, `date`,
  `datetime`, `time`, `string`, `binary`, or `None`).
- A date parameter takes a `date` or a text `YYYY-MM-DD`.
- `rows()` gives dicts; `rows(Order)` gives your dataclass or pydantic class. A dataclass
  takes the columns it has a field for.
- Money and decimals are `Decimal`, dates are `date`. A column of money is `Decimal` whatever
  the source kept it in; a money value that is no number stays the text Jay gave, so that a
  sum over it fails aloud. A source's own times have no time zone, and none is added.
- A source read over SOAP loses one difference: an empty cell comes as `None` or as an empty
  text, and which it was cannot be known.
- A dataclass whose field no column matches does not fit, with or without a default (a field
  with `init=False` is left alone). A pydantic class follows pydantic's own rules, so a
  default there does stand in for a column that is not there.
- **Never a short list by surprise.** One read holds at most 10,000 rows and 8 MB. If the
  result is not whole, `rows()` raises `NotWhole`; `rows(part=True)` takes what there is. A test can
  [play that](behaviour.md#test-it-with-no-jay), and made-up rows.
- `sample` means the rows are made up: this machine or person may not see the real ones. A
  `test` server always gets them, as it stands for nobody; a `live` one gets the company's; a
  laptop gets what its person may see, else made-up rows. It is also said once in the log.
- A server reads only if it was [paired](pairing.md#pair-a-server) with `--run`, and reads the
  company's rows only with `--live` too.

A read that fails raises a `JayError`: `QueryUnknown`, `WhichSystem`, `WhichProject`,
`InvalidArguments`, `ClosedKinds`, `Busy` (with `retry_after` where Jay gives it),
`NotAllowed`, `NotWhole`, or `JayError` itself. A program that names no system stays on the one
its project read the key on, apart for test and live. With the code `source_refused` the company's
system refuses the query itself (a column that is gone, broken SQL): it will refuse it again, and
whoever approved the query in Jay has to look at it. `Stopped` means the company stopped its
programs. While Jay restarts (no answer, 502, 503), or answers `busy` to a read or a list, it is
asked again for up to a minute and a half, never past the time of a call that `serve` runs; any
other refusal is not. One call may wait two minutes.

A machine with one pairing uses it. With several, name one: `Jay(machine=...)` or
`JAY_MACHINE`. A person on several projects names one: `Jay(project=...)` or `JAY_PROJECT`.
A running program counts as one copy of its pairing, and gives its place up when it ends; a
`multiprocessing` worker ends without doing so, and its place stays taken until Jay frees it.

In an `asyncio` program use `AsyncJay`: `await jay.query(...)`, `await jay.queries()`,
`await jay.serve(tools=[...])` and `async with jay.track(...)`. A read whose task is cancelled
cuts its connection; a cancelled `serve` ends as at `stop()`, and so does SIGTERM, but not on
Windows or in a loop outside the main thread. An `async def` tool runs on a loop of its own, so
a pool made on your program's loop does not work inside a tool.

## Ask a question

Where no query was prepared, ask. Jay works the question out, and your program gets words only
when each figure in them was found in what Jay read.

```python
from datetime import date

from jay_sdk import Jay

asked = Jay().ask("Which of this week's orders are late?", key=f"late-orders:{date.today()}")
print(asked.answer)
for row in asked.rows():
    print(row)
```

- A question is 1 to 2,000 characters. The company's owner opens reading for the project and
  sets its monthly sum first, and a machine or person that gets sample rows cannot ask.
- `ask` comes back once the run has started; `.answer`, `.unverified_answer` and `.rows()` wait
  for its end, `timeout` seconds from the start in all (300 unless you give it).
- **The key.** The same `key` with the same question finds the run that is there, ended or not,
  and costs nothing. A night's program uses its name and the date. It is 1 to 64 of
  `A-Z a-z 0-9 . _ : -`, and finds its run for at least 24 hours. Without `key=` each call is a
  new question; a run that failed is asked again with a new key.
- A program that is killed, or left by Ctrl-C, leaves its question running and paid; the same
  `key=` finds it again. A start that was never answered says the key it was sent with.
- `timeout` is seconds, 0 or more; `math.inf` waits for the end.
- `rows()` reads as a query's `rows()` does, `Decimal` and `NotWhole` included. Where the answer
  read several sets, name one with `set=`; the error lists their numbers and row counts.
- `asked.progress()` yields each step Jay takes (`number`, `step`, `tool`), never words of the
  answer.
- `asked.cancel()` asks the run to stop.

What reading an answer raises:

| Error | What it means |
| --- | --- |
| `UnverifiedAnswer` | A figure was not found in what Jay read; `.unverified_answer` has the words. |
| `NoEvidence` | Jay read nothing the answer rests on; `.unverified_answer` has the words. |
| `ApprovalRequired` | The question needs a person's approval in Jay. |
| `ClosedKinds` (a `Refused`) | Jay refused; `kinds` names the data that may not go to this project, or what the company's check found in the answer, and may be empty. |
| `RunFailed` | The run failed, was cancelled, or ended in a way this version does not know; `code` says which. |
| `NotReady` | The time is over; the run goes on, and the same key finds it. `run_id` names it. |

`ask` itself raises what Jay refuses at the start: `NotAllowed` (reading not opened, no monthly
sum, sample rows only), `Busy` (the day's or month's sum is spent, too many questions wait, reads
are paused), or `Refused` (the key stands for another question).

With `AsyncJay`, `await jay.ask(...)` gives the same object back with its run ended:
`(await jay.ask("...")).answer`. `answer` and `unverified_answer` then never wait; rows and
cancel are `await asked.rows()` and `await asked.cancel()`, and there is `async for step in
asked.progress()`. The question is sent at the first `await`; a cancelled one leaves the run.
Each wait holds one of asyncio's default threads, so about `min(32, CPUs + 4)` asks can wait at
once; the rest queue.

## Every morning

A server paired with `--run --live`, a `jay.env` only its user can read (mode 600), and one
line in the crontab of the user that ran `jay machine enroll`:

```sh
JAY_REPORT_KEY=...                # only if the program reports its runs
JAY_STATE_DIR=/srv/late/state     # the one you enrolled with; no line if you set none
TZ=Europe/Istanbul                # whose "yesterday": `date.today()` is the machine's
```

```cron
0 7 * * * cd /srv/late && set -a && . ./jay.env && set +a && .venv/bin/python main.py >>late.log 2>&1
```

- The hour in the cron line stays the machine's; `TZ` is for the program.
- Put the day in the file's name, `Path(f"late-{day}.csv")`, so that an old file is never
  taken for today's.
- An error ends the program with 1. When the company has stopped its programs it gets
  `Stopped` and ends as you write it; [the example](../examples/late_orders/main.py) ends
  with 0 and writes nothing.
- A server's pairing lasts a year, and closes after 90 days without a call. `jay doctor`,
  run with the same settings, says its last day.
