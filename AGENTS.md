# For coding agents

Jay is an AI agent for companies. With this version of `jay-sdk` you can write:

- a read of a query the company approved (`jay.query`);
- a question nobody prepared (`jay.ask`);
- a tracked program, which tells Jay that a run of it began and ended (`jay.track`);
- a tool, a function of the company's that Jay calls (`@tool`, `jay.serve(tools=[...])`; see
  `docs/tools.md`; keep customer data out of `ToolError`'s words);
- an agent's declaration (`Agent`, `serve(agents=[...])`, `jay.agents.run`; see `docs/agents.md`).

Nothing else exists here, so do not invent other methods.

## A tool

```python
from jay_sdk import Jay, ToolError, tool


# title: the name people read. returns: of "personal", "salary", "cost_margin", "price"
@tool(effect="read", returns=(), title="Open orders")
def open_orders(line: str) -> int:
    """Open orders of a production line, L1 or L2."""  # Jay chooses the tool by this
    if line not in ("L1", "L2"):
        raise ToolError("No such line; the lines are L1 and L2")  # words for Jay
    return 2


if __name__ == "__main__":
    Jay().serve(tools=[open_orders])
```

Read only, whole annotated types, money as `Decimal`. Say every marked kind the result holds in `returns`. The key of
your own system comes from the environment, never from the code. A tool may run twice. Test with
`FakeJay().call(open_orders, line="L1")`, with values as Jay sends them (a date and a `Decimal` as
text). Types, limits and a tool that calls a service are in `docs/tools.md`. Asked for a tool that
writes, changes or sends: it cannot be built with this package; offer one that returns the values
for a person to enter.

## Reading

```python
from jay_sdk import Jay


def main(jay: Jay) -> None:
    orders = jay.query("open_orders", due_before=date(2026, 12, 31))
    for row in orders.rows(Order):  # your dataclass or pydantic class; raises if not whole
        handle(row)
```

The key and its parameters come from `jay.queries()`: never guess them. Money is a `Decimal`;
a `float` value is refused. `rows(part=True)` only where a short list is right. Do not log
rows. In tests, `FakeJay(answers={"open_orders": [{...}]})`; `part=["open_orders"]` makes it not
whole, `sample=["open_orders"]` made-up rows. In `asyncio`, `AsyncJay`.

## Asking

```python
asked = jay.ask("Which orders are late?", key=f"late-orders:{date.today()}")
send(asked.answer)  # raises unless every figure was found in what Jay read
```

Use `query` where a query exists: it costs nothing and gives the same result each time. Do not
catch `UnverifiedAnswer` only to send `unverified_answer` on as if it were checked. In tests,
`fake.answers("Which orders are late?", "Two are late.", rows=[...])`.

## Reporting a run

```python
from jay_sdk import Jay


def main(jay: Jay) -> None:
    with jay.track("finance__night-invoices") as run:  # one block per run
        sent = send_invoices()
        run.note(f"{sent} invoices sent")


if __name__ == "__main__":
    main(Jay())  # reads JAY_REPORT_KEY and JAY_BASE_URL; not at import, so a test can call main
```

A run that cannot be reported waits on disk (`Jay(state_dir=...)` or `JAY_STATE_DIR`) and is
sent by a later run: do not write a retry around `track`.

The whole interface: `Jay(...)` and `AsyncJay(...)`, `jay.queries()`,
`jay.query(key, system=None, params=None, **values)`, `Result.rows(kind, part=False)`,
`jay.ask(question, key=None, timeout=300)`, `Answer.answer`, `.unverified_answer`,
`.rows(kind, set=None, part=False)`, `.progress()`, `.cancel()` (their errors
`UnverifiedAnswer`, `NoEvidence`, `ApprovalRequired`, `RunFailed`, `NotReady`, `Refused`),
`jay.track(program, run_id=None)`, `run.id`, `run.note(text)`, `run.cost(usd=...)`,
`Stopped`, `JayError` and its kinds (`NotWhole`, `QueryUnknown`, `WhichSystem`,
`WhichProject`, `InvalidArguments`, `ClosedKinds`, `Busy`, `NotAllowed`); for tools `tool`,
`Rows`, `ToolContext`, `ToolError`, `jay.serve(tools=..., agents=...)`, `Agent`, `Limits`,
`TryAgain`, `Worked`, `Percent`, `Places`, `jay_sdk.abilities`, `jay.agents.run` and `get`, `NotMet`,
`RunStopped`, `jay.agents.conversation`, `AgentRun.say`, `.files` and `File.save`, `FakeJay.script`, `jay init --agent`, `jay.stop()`, `FakeJay.call`. Neither `note` nor `cost`
raises: what cannot be taken is left out with a warning. A `Jay` is not pickled or copied:
make one in each process. In tests,
`jay_sdk.testing.FakeJay(stopped=[...])` is a `Jay` for `main(jay)` and records `runs`.

## Mistakes that matter

- **A key in the code.** `Jay(report_key="jrp_...")` puts it in the repository. Leave
  the argument out and set `JAY_REPORT_KEY`.
- **Customer data in a note.** No names, numbers of records, addresses or exception
  texts. `run.note(str(error))` is wrong.
- **One run id every night.** `run_id="night-job"` makes every night the same run, and
  Jay refuses it. Leave `run_id` out.
- **The block inside a generator** that someone may leave half-way. A block that does not
  reach its end is told as `failed`: put it round the whole work.
- **`Stopped` caught and ignored.** It means the owner asked the program not to run.
  Do not do the work in an `except` around it, and beware of `except Exception` around
  the block with a retry: it catches `Stopped` too. To handle it, do nothing more:

  ```python
  try:
      main(Jay())
  except Stopped:
      sys.exit(0)
  ```

- **The work outside the block.** Only what is inside `with` is reported and can be
  stopped.
