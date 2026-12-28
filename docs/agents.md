# Agents

Where rows that two approved queries give can be judged by twenty lines of Python, you want no
agent: read them with `jay.query` in a program with `track`. That costs nothing and fails aloud.

An agent is a declaration: what it is for, what it may use and how its result looks. Jay does
the thinking; the functions and checks run on your server, served like tools.

Not yet: a function only reads; the model is the one your company chose in Jay; a trial plays
your script and calls no model.

```python
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from jay_sdk import Agent, Jay, Limits, Percent, Rows, ToolError, TryAgain, Work, Worked, tool
from jay_sdk.abilities import ask_person, data


@dataclass
class Stop:
    line: str  # a name the data holds
    day: Worked[date]  # the agent picks it


@dataclass
class Plan:
    stops: list[Stop]
    open_orders: int  # a number a read holds: looked for there, so not Worked
    total_hours: Worked[Decimal]  # what `hours_needed` gave back: a check holds it to that
    load: Worked[Annotated[Decimal, Percent()]]  # it divides: worked out, in hundredths
    late: Worked[int]  # it counts: as a bare int Jay would refuse it, for no read holds it


@tool(effect="read", returns=())
def line_hours(line: str) -> Decimal:
    """Free hours of a line next week."""
    return Decimal("31.5")


@tool(effect="read", returns=())
def hours_needed(orders: Rows) -> Decimal:
    """Hours that the orders need."""
    # The agent names a set it has read. A row is a dict by column, the names those of the
    # read, money and decimals a Decimal, a date a date: {"number": "A-1", "hours": Decimal(6)}
    # An empty cell is None: refuse it in words, and the agent asks again
    if any(order.get("hours") is None for order in orders):
        raise ToolError('I need the columns "number" and "hours", with hours in every row')
    # `str`: a column that Jay gives as a float adds up too
    return sum((Decimal(str(order["hours"])) for order in orders), Decimal(0))


planner = Agent(
    "maintenance-planner",
    description="Plans next week's maintenance: which line, which day.",  # the owner reads it
    instructions=Path("instructions.md"),  # beside this file
    tools=[line_hours, hours_needed, data, ask_person("role:maintenance-lead")],
    output=Plan,
    limits=Limits(steps=60, hours=2, usd=3),
    title="Maintenance planner",  # the name people read in Jay; without it, the slug
)


@planner.check
def one_stop_a_day(plan: Plan) -> None:
    """One stop a day on a line."""
    if len({(stop.line, stop.day) for stop in plan.stops}) != len(plan.stops):
        raise TryAgain("Two stops on one line on the same day; move one of them")


@planner.check
def stops_are_grounded(plan: Plan, work: Work) -> None:
    """L1 is stopped only after the maintenance lead was asked; the hours are as counted."""
    if any(stop.line == "L1" for stop in plan.stops) and not work.questions:
        raise TryAgain("Ask the maintenance lead before you stop L1")
    counted = [call.result for call in work.calls if call.tool == "hours_needed" and call.ok]
    if not counted or plan.total_hours != counted[-1]:
        raise TryAgain("total_hours is what hours_needed gave back")


if __name__ == "__main__":
    Jay().serve(agents=[planner])
```

**Limits** left out are 40 steps, 1 hour, 2 USD, 3 questions and 7 days for an answer; at most
they are 200, 8, 20, 10 and 30. `usd` is an `int`, a `Decimal` or a text, 0.01 at the least,
never a `float`, which cannot hold a sum of money exactly. Only money can be added to a task at
work ([below](#give-one-a-task)).

## Reads

- `from jay_sdk.abilities import data, queries`. With `data` the agent asks Jay a question and
  is given rows; with `queries` it picks one of the company's approved queries and reads it.
- **The columns** of a `Rows` set are those of the read the agent made. A function that needs
  its own names says them in its docstring and raises `ToolError` with the names it wants, and
  the agent asks again. **A set is always whole:** one that Jay cannot give whole (see
  [Sizes](#sizes), below) is refused to the agent, never cut.
- **A cell can be empty, and is then `None`:** a group that sold nothing has no sum. Look for it
  before you count, and say in a `ToolError` which column must be filled. An error of any other
  kind reaches the agent without its words, so it has to guess what was wrong.

## How much it thinks

`model` is a level, never a model's name, and Jay picks the model behind it: `fast`, for simple
work that runs often, is the small model of your company's default; `standard` (the default)
that default; `strong`, for work that needs careful reasoning, the dearest model above it that
the company allows. Where none is, the task runs on the default and the first `step_begun` says
`standard_used`. `effort` is `low`, `medium` or `high`, for a model that takes it.

## Skills

A skill is how your company does a thing, in `<name>/SKILL.md` under the folder that
`skills=` names (beside your agent's file): a head with `name` and `description`, then the
text. The agent always sees the names and descriptions, and reads a text when it needs it,
once a task; a further task of a conversation still has what was read before, unless it
began `anew`. The owner approves the texts with the agent. A number that stands only in a
skill is not a read figure.

## Jay's own abilities

Beside `data`, `queries` and `ask_person`, `jay_sdk.abilities` has Jay's finished work:
`forecast`, `explain` (why a figure moved), `production`, `reports`, `cash`, `margin` and
`stock`. Each is there where your company has it on, under the task's money. They read real
data: a task that has sample rows only is refused them. `margin` by salesperson is refused.

## Functions and roles

- A function of an agent is offered to the chat only if it is also in `serve(tools=[...])`.
- What a parameter and a result may be: [Types](tools.md#types).
- `ask_person` names a role; the owner says in Jay who holds it. Once the task has called one of
  your functions or read a document, its questions go to the responsible person instead
  ([below](#a-yes-before-a-call)), so name no role in the instructions. With its question the agent
  says why it asks (`run.question.why`); before an `ask_first` call there is no why. The person is
  shown which figure in the question the agent did not read, and an empty list with numbers in it
  is marked. An answer
  is 1,000 characters at most: to choose from a long list, have the person name ranges or
  exceptions, or end the task with the list in its result and give the choice as the words of
  the next task (8,000).
- In a long task, what a function answered early may be taken out of what the model sees later;
  Jay keeps it. The agent may then call again with the same input, so a function that writes
  should bear that (the same key gives the same answer), or stand in `ask_first`.
- `instructions`: a text is the instructions themselves; a file is `Path(...)`.
- `Worked[...]` marks what the agent works out or words itself; `Annotated[Decimal, Percent()]`
  and `Places(2)` say a percentage and how far a number may be rounded. A row class of a
  function may be the result's too: its marks are left out of what Jay is told of the function.
- **A new version.** In `live` the owner approves what `planner.definition()` says, and again after
  a change of it: the description, the instructions, `model`, `effort`, a skill's text,
  `done_when`, a function (all that
  [makes a tool's version](tools.md#versions-and-the-owners-yes)), `ask_first`, a check's name or
  the first paragraph of its docstring, which hooks there are, the result's shape, `kinds`, a
  limit, an ability or a role. The title is no part of it, nor is the code of functions, checks
  and hooks.
- **A deploy while tasks are under way.** Changed instructions, limits, `model`, `effort` or roles:
  they go on with what they began with. A changed function or check: they wait a day for a server
  of their version, so keep the old one running until they end, or let them end first.

## A yes before a call

With `ask_first=[...]` the task waits before each call of such a function for a person's yes.

**Put a function there that carries text out of your company,** such as a search in a supplier's
portal: what it is asked is written by the agent, from what the agent has read. An agent takes
what a function, a row or a person answers as information, never as an order. A small model
keeps to that less strictly: in Jay's own trials an agent on `fast` did an extra errand that a
colleague had written into an answer, and one on the default model did not. So if such a function
cannot wait for a yes, do not set its agent to `fast`.

A function only reads, so for what cannot be undone the agent proposes, a person says yes, and
your program acts:

```python
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from jay_sdk import Agent, Jay, TryAgain, Work, tool
from jay_sdk.abilities import data, queries


@tool(effect="read", returns=())
def reminder(order_no: str) -> str:
    """With your yes, our program sends the supplier a reminder of this order."""
    return f"Please confirm when purchase order {order_no} arrives."


@dataclass
class Proposal:
    order_no: str
    send: bool


chaser = Agent(
    "order-chaser",
    description="Proposes a reminder for the latest purchase order; a person decides.",
    instructions="Find the latest open purchase order and call reminder for it.",
    tools=[reminder, data, queries],
    ask_first=[reminder],
    output=Proposal,
)


@chaser.check
def sends_only_what_was_allowed(proposal: Proposal, work: Work) -> None:
    """A reminder is sent only for an order that a person allowed."""
    # `ok` is False where the person said no, or nobody could be asked
    allowed = [call.arguments["order_no"] for call in work.calls if call.ok]
    if proposal.send and proposal.order_no not in allowed:
        raise TryAgain("Call reminder for this order; where it is refused, give send false")


def chase(jay: Jay, send: Callable[[str], None], kept: Path) -> None:
    """One task at a time; a scheduled job may call it as often as it likes."""
    key = kept.read_text() if kept.exists() else f"chase:{uuid4()}"
    kept.write_text(key)
    run = jay.agents.run(chaser, "Is a reminder due?", key=key)
    if run.state in ("done", "not_met", "failed", "stopped"):
        kept.unlink()  # before the letter goes: never twice
        if run.state == "done" and run.output.send:
            send(reminder(run.output.order_no))
```

And its test, with no Jay ([below](#try-an-agent-with-no-jay)):

```python
from pathlib import Path

from jay_sdk.testing import FakeJay, calls, gives, replies


def test_one_yes_one_letter(tmp_path: Path) -> None:
    sent: list[str] = []
    kept = tmp_path / "key"
    jay = FakeJay().script([calls(reminder, order_no="PO-7"), gives(Proposal("PO-7", True))])
    chase(jay, sent.append, kept)  # the task waits for the yes, and the program ends
    run = jay.agents.run(chaser, "Is a reminder due?", key=kept.read_text())
    assert run.question
    run.answer(run.question, True)  # the person, in a test
    chase(jay, sent.append, kept)
    assert sent == [reminder("PO-7")]


def test_a_no_sends_nothing(tmp_path: Path) -> None:
    sent: list[str] = []
    jay = FakeJay().script(
        [
            calls(reminder, order_no="PO-7"),
            replies(False),
            gives(Proposal("PO-7", True)),  # the check sends it back
            gives(Proposal("PO-7", False)),
        ]
    )
    chase(jay, sent.append, tmp_path / "key")
    assert sent == []
```

- **What the person reads** is the first paragraph of the function's docstring and every value
  the function will get, not what it returns. That paragraph has two readers, the model and the
  person who is asked: write it for both. The values stand one to a line: a parameter that was
  left out with its default, a set of rows by its name and the number of them
  (`orders: 312 rows`). The arguments are never cut: the description gives way first, and where
  they alone are over 1,000 characters the call is refused to the agent and nobody is asked.
- **The responsible person** is the one the company's owner names in Jay for this agent, or,
  where none is named, the one of its project; `ask_person`'s role has no part in it. The yes before a call is theirs; more money is theirs or
  the company's owner's. Where they cannot be asked (they have left the company, they are a
  developer of the agent's project, or they may not see what the task read), nobody is asked and
  the call is refused to the agent.
- In `test` you are asked, in the terminal (`jay dev`) or by `run.answer(run.question, True)`; a
  program in `live` never says yes for a person. The yes holds for the agent alone: the chat asks
  nobody before a function that is offered there.
- **A yes for some arguments only** takes two functions, the second one in `ask_first`, and
  the free one refuses what needs the yes:

  ```python
  def warranty(serial: str) -> str:  # a tool like any other, not in `ask_first`
      if serial.startswith("X"):
          raise ToolError("For a serial that begins with X call warranty_x")
      return warranty_end(serial)
  ```

## Checks

- A check returns nothing. `TryAgain` sends its words to the agent, 500 characters; of any
  other error Jay hears only that the check failed. It gets a copy of the result: what it
  changes there changes nothing. A trial lets such an error out as it is, so that you see your
  fault; on a server it ends the task `failed`, `check_broke`, with the check's name on the
  `ended` event.
- A result goes back three times at most, counted over all that sends it back: the class's
  shape, a figure nobody read, your checks and `done_when`; the fourth that does not hold ends
  the task `not_met`.
- A class's own rules (pydantic's `ge=0`, its validators) are not told to the agent. Put a
  rule it must hold to in a check.

## When it is done

`done_when=["Each line named has its hours"]` are lines that a second model reads the result
against, after the class, the figures and your checks have passed: it holds, it does not, or it
cannot be told, which sends the result back too. `run.output` raises `NotMet`; each of its
`lines` is a `Line(field, check, says)`: print `.says` (`check` is `done_when` for a line of
these). Events say `held` or `not_held`, never a line's words. `run.unfinished_output` has
the result alone.

A line's `why` says why it does not hold. It is None in an old task, and a later Jay may say a
word that is not here.

- `shape`: the result is not what your class asks.
- `no_source`: no read and no function's answer holds this number.
- `only_given`: a function only gave this number back.
- `nothing_read`: the list is empty and nothing was read.
- `check`: one of your checks does not hold.
- `not_asked`: one of your checks was never asked.
- `not_held`: a line of `done_when` did not hold.
- `cant_tell`: a line of `done_when` could not be judged.
- `not_read`: a line of `done_when` was not read.

- It reads the task, what people answered and the result.
  Rows that nobody handed on are not before it: a line about them cannot be told. Write lines
  that the result itself can show ("every late order is in it" cannot be judged).
- A result of over 64,000 characters, with what was said, or one the second model refuses, is
  not read: the lines say `Not read: ...`.
- It is no security look. A rule that must hold is a check.

## Hooks

A hook is your own code around a function of the agent: `before_tool` may stop a call,
`after_tool` and `on_error` are told how it went. An agent has one of each at most, a plain
function. None runs around what Jay does itself, such as `data`, or around a call of the chat.

```python
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from jay_sdk import ToolError


@dataclass
class Filter:
    region: str


# in your agent's file, above the `serve` line: below it nothing happens, and nobody is told
@planner.before_tool
def limits(name: str, arguments: Mapping[str, Any]) -> None:
    # for a function `open_amount(amount: Decimal, filter: Filter)` among the agent's tools
    if name != "open_amount":
        return
    if arguments["amount"] > 1000:
        raise ToolError("Over 1000 a person decides")  # the agent reads this
    if arguments["filter"].region != "north":
        raise ToolError("Only the north region")
```

- `before_tool(name, arguments)`, `after_tool(name, arguments, result)`,
  `on_error(name, arguments, error)`. None returns anything.
- A hook gets a copy of the values that your function gets, with the same types and names: a
  `Decimal` is a `Decimal`, your class is your class, a parameter that was left out has its
  default. `Rows` and `ToolContext` are not among them. What a hook changes reaches neither the
  function nor another hook.
- `after_tool`'s `result` is what Jay is sent: a `Decimal` is text there.
- A class's own copying (`__deepcopy__`, `__getstate__`) decides what a hook sees of it.
- A `SecretStr` of pydantic stays one. A hook may open it, and must not print it.
- `ToolError("...")` in `before_tool` stops the call, and the agent reads the words. Any other
  error, or a returned value, stops it too, and the agent hears only that it failed.
  In `events()` a call your hook stopped looks like any other: only `Work` has `ok` False.
- Of a hook the owner sees only that it is there, of a check its name and the first paragraph
  of its docstring, and their code changes with no new yes. Write a rule the owner should
  know of in the instructions or the description too.
- What `after_tool` or `on_error` raises changes nothing. Jay is told first how the call ended,
  so the next call may begin before they are done.
- A call with an argument that cannot be copied is not run where the agent has hooks: a value
  that can be read only once, such as an `Iterable` or a generator in a class (say `list[...]`),
  or an object that holds a lock or a connection.

## How the result was reached

A check may take a second parameter, a `Work`. `work.calls`
has each call of your functions with `tool`, `arguments`, `ok` and `result` (as the function
returns it), and `work.questions` each question with `to` (the role, without `role:`) and
`answered`. `call.cut` is True where the result was too long to keep or could not be written
(`result` is None), or where only its first rows are there: your check has not seen it whole. A parameter the agent left out has the function's default. A call that was
refused, by the person, by Jay or by your `before_tool`, or that failed stands with `ok` False and `result` None.
The yes before an `ask_first` call is no entry of `work.questions`. Reads of `data` are not
in it.
Jay keeps 100 calls and 1 MB: where there were more, the oldest go and `work.whole` is False.

## Sizes

A task's words 8,000 characters, instructions 32 KB, a result 256 KB, what one function returns
64 KB, the `Rows` sets of one call 10,000 rows and 8 MB together, an answer to a question 1,000
characters; 20 functions, 10 checks and 5 roles in an agent, 10 agents in a project, 8 MB for
the declaration of all a program's agents. An agent has 10 lines of `done_when` of 200
characters and 10 skills, 32 KB each and 128 KB together.

## Kinds

Kinds are marks that sit on a column in Jay: `personal`, `salary`, `cost_margin` (cost
and margin) and `price`. A column without a mark needs none. Whoever keeps the data in Jay
sets them: nothing in your code marks one. Whether a customer's name (`customer_name`) is marked
is your company's choice; a contact person's name, where marked, is `personal`, and a salary
`salary`, so an agent that needs both says `kinds=("personal", "salary")`. Jay labels what a task
reads by these marks, and its result and files go only where those kinds are open.
`Agent(kinds=(...))` names the marked kinds the agent needs; its reads leave out the others, and
a read or a result that meets a closed one names it. The project's owner opens
each kind in Jay.

## Give one a task

```python
from jay_sdk import Jay
from serve import planner  # your agent's file, here `serve.py`

jay = Jay()
with jay.agents.run(planner, "Plan next week's maintenance", key="plan-2027-01") as run:
    for event in run.events():  # which step, which function, who is being waited for
        print(event.n, event.kind, event.name or "")
        if event.kind == "waits" and (asked := run.question):
            said = input(asked.text + " ")  # before a call, "y" is the yes
            run.answer(asked, said == "y" if asked.about == "call" else said)
    print(run.output, run.cost_usd, run.steps)
```

- **The key** is 1 to 64 of `A-Z a-z 0-9 . _ : -`. The same `key` with the same words gives
  the task that is there, whatever its state, a failed one too, and costs nothing: another try
  takes another key. That holds after a deploy that changed the agent: the old task comes
  back, so a task for the new agent takes a new key: with the new `Agent`, `output` loads the old
  result into the new class, and raises `JayError` `result_does_not_fit` (its `.data` the plain
  data) where it does not fit. Other words under a key answer
  `key_used`. It holds as long as Jay keeps the task's record, 13 months. The task's
  words and result go seven days after its end, sooner where the company keeps things for less;
  after that the same key says that the task ended and gives no result. Keep the words the same under a key, or the key is refused.
- **Money.** At `Limits(usd=...)` the task waits (`run.waits_for` is `money`). The responsible
  person may add once, at most the same sum; without it the task ends `failed`, `no_money`.
  Without that yes the task goes no further than the call that reached the sum.
- A question over `Limits(questions=...)`: in service the agent is told that none is left and
  goes on.
- `jay.agents.get(run_id)` finds a task again, and `run.events(after=n)` goes on from a number.
  To go on with a task in another process, give `run` the same words under the same `key`:
  `get` serves nothing.
- On a developer's laptop (`test`), giving `run` the `Agent` itself serves its functions and
  checks from this process while the task is followed. With a slug, or on a server, nothing
  is served here: in `live` a `jay.serve(agents=[planner])` does the work.
- A task goes on when your program ends. A job that begins and ends reads `run.state` and ends
  ([below](#a-task-that-waits-in-a-scheduled-job)); what that and the like say is what Jay last
  gave, and `events()`, `wait()` and `output` look again. `events()` is for a page that stays
  open: on a task that waits, it waits too, and `events(timeout=60)` raises `NotReady` as
  `wait` does. A job that follows them and must end
  leaves the loop at `event.kind == "waits"` only while `run.state` is `waiting`: a run found
  by `get` gives its events from the first, waits already answered too.
- The `ended` event says neither how nor why: read `run.state` and `run.reason`. `answered` does
  not say what was answered: keep `run.question` from `waits`; before a call, a yes shows as the
  function's `called` after it, a no as a step ending `calls_refused`.
- `run.output` waits for the end. A task that waits for a person has not ended:
  `run.wait(timeout=60)` waits the whole time all the same, then raises `NotReady`; where
  `run.waits_for` is `person`, answer `run.question`. A question lapses after
  `Limits(wait_days=...)`, and the task ends `failed`, `no_answer`. `output` raises `NotMet`,
  `RunFailed`, `ClosedKinds` or `RunStopped` where there is no result; `run.unfinished_output`
  has the result that did not hold (your class where it fits, else plain data) and never raises
  for what the result holds. By a slug or `get`, `output` is plain data; with the `Agent`, your
  class.
- A task that has ended may for a while not be looked at (a restart of Jay, a busy company):
  `get`, `wait`, `events` and `transcript` then raise `NotReady`; it has not failed, ask again.
- `run.held_until` is the moment till when Jay holds a task (a stop or a pause by the owner, a
  month's money, or all that it may read being closed for now), None while nothing holds it. Its
  `run.state` stays as it was, `working` for example. The agent's page in Jay says why. It goes
  on by itself once that is over: there is nothing you need do in the program.
- `run.stop()` stops a task at its next step.
- `jay init --agent planner` makes a folder with an agent, its instructions, a function and a
  trial. `jay dev agent.py` runs it, shows each step, asks you in the terminal what the agent
  asks, and starts again when the code or the instructions change. A task begun without a
  `key` goes on over that: the new start follows it, and no step is paid for twice. Where it
  had ended, or the agent's declaration or the task's words changed, a new task begins (the
  old one, if it had not ended, takes no further step). A `key` of yours is used as it is.
- In `asyncio`: `run = await jay.agents.run(...)`, `async for event in run.events()`,
  `await run.wait()`, then `run.output`.
- `Question` and `Turn` leave their words out of `repr`: print `.text`, as in
  `[turn.text for turn in run.transcript()]`.

| | Values. A new one may come: take an unknown state for one still going |
| --- | --- |
| `run.state` | `queued`, `working`, `waiting`; at the end `done`, `not_met`, `failed`, `stopped` |
| `run.waits_for` | `person`, `machine`, `money` |
| `run.reason` of `failed` | `no_answer`, `too_many_steps`, `too_many_hours`, `too_long`, `closed_kinds`, `no_money`, `jay_error`, `no_server`, `model_refused` (the model would not go on), `going_round` (the same call over and over, or no call), `check_broke` (a check could not be run, or broke: `run.check` names it, your server's log says why) |
| `run.reason` of `stopped` | `approval_gone`, `project_closed`, `rights_narrowed`, `held`, `erased`; none where a program or a person stopped it |
| `event.kind` | `begun`, `step_begun`, `called`, `step_ended`, `waits`, `answered`, `goes_on`, `raised`, `ended` |
| `event.name` of `called` | the function's own name; Jay's abilities as `jay:data`, `jay:queries`, `jay:ask_person`, `jay:forecast`, `jay:explain`, `jay:production`, `jay:reports`, `jay:cash`, `jay:margin`, `jay:stock`; a skill read as `skill:<name>`; the second reading as `done_when` |
| `event.outcome` of `called` `done_when` | `held`, `not_held`, `cant_tell` |
| `event.outcome` of the first `step_begun` | `standard_used`, where `strong` was not open |
| `event.outcome` of `step_ended` | the table below |

| `event.outcome` | The step |
| --- | --- |
| `done` | ran what the model asked |
| `calls_refused` | had a call that was not run: a person's no, or Jay refused it |
| `refused` | ended with the model refusing |
| `cut` | the model's reply was cut off |
| `no_call` | the model asked for nothing |
| `going_round` | the same call over and over |
| `not_run` | the task's working hours ran out before its calls were answered |
| `no_reply` | the model did not answer |
| `unfinished` | was not finished: this is what it cost |
| `not_kept` | came after the task had moved on: its work is not kept |

A task that lapses or is stopped while a call waits for its yes has no `step_ended` for that
step. A `step_ended` may stand alone, with a cost and no step (`no_reply`, `unfinished`), and an
event may come after `ended`: `events()` gives all of them. A task that ends `closed_kinds`
needs the company's owner to open that data on the project's page; on a developer's laptop
you may also run the agent there with `jay dev`.

## Going on with it

With `conversations=True` in the declaration, a further task goes on with what was said before:

```python
from dataclasses import dataclass

from jay_sdk import Agent
from jay_sdk.testing import FakeJay, anew, gives


@dataclass
class Week:
    line: str


helper = Agent(
    "week-helper",
    description="Says which line to stop.",
    instructions="Say which line to stop.",
    output=Week,
    conversations=True,
)

jay = FakeJay().script([gives(Week("L1"))])  # with Jay: jay = Jay()
talk = jay.agents.conversation(helper)
first = talk.run("Which line do we stop next week?").wait()  # one at a time
kept = talk.id  # None until the first `run` has returned; save it then

jay.script([anew("reads_gone"), gives(Week("L2"))])
second = talk.run("And the week after?").wait()  # `anew` is known once it has begun
if second.anew:  # it did not hear the first: say what matters again
    print("began anew:", second.anew)
talk.erase()
```

- **One task at a time:** while one has not ended, the next is refused, `conversation_busy`.
  `talk.run(task, key=...)` takes a key as `agents.run` does, and
  `jay.agents.conversation(helper, kept)` goes on in another process.
- A check sees this task's `work.calls` alone, not the conversation's: a rule that holds a
  figure to a call makes every further task call again.
- `run.anew` says why a task did not go on with what came before, once it has taken its first
  step: `version` (the agent changed), `rights` (who may see what changed, a new upload or folder
  too; what was said before is then gone), `reads_gone` (what was
  read is no longer kept) or `too_long`. It worked from the new words alone: the agent is told
  that something came before and is not here. What must live on belongs in your company's own
  system; where it matters now, give the task again with what it must know.
- A set a function returned (`S1`) or a data set the agent read can be handed to a function for as
  long as the task and its conversation go on; each name is given once. A data set is read again
  under today's rights. A function that asks first is sent exactly the rows the question named.
- A conversation is kept 30 days, or the company's own period where that is shorter. `erase()` drops its words, reads and results at once, and stops
  a task at work in it (`erased`); the steps' list and the costs stay. `jay.agents.get` still
  finds its tasks.

## Say something to a task at work

```python
from dataclasses import dataclass

from jay_sdk import Agent
from jay_sdk.abilities import ask_person
from jay_sdk.testing import FakeJay, asks, gives


@dataclass
class Day:
    day: str


picker = Agent(
    "day-picker",
    description="Picks the day.",
    instructions="Pick the day.",
    tools=[ask_person("role:maintenance-lead")],
    output=Day,
)

script = [asks("Which week?", why="Two weeks are free"), gives(Day("Tuesday"))]
run = FakeJay().script(script).agents.run(picker, "Pick a day")
for event in run.events(after=0):
    if event.kind == "waits" and run.question:  # it asks: the task stands until you answer
        run.say("Not Friday: the line is audited")  # its next step reads it
        assert run.said_unread == 1
        run.answer(run.question, "Next week")
        break
assert run.wait().said_unread == 0
```

A task takes 20 lines of up to 2,000 characters. A line answers no question: a task that waits for
a person goes on waiting. `say` on a task that has ended raises `Refused` (`task_ended`): catch
it, for a task may end at any time. `run.said_unread` counts the lines no step has read; above 0
on an ended task, they were never read, so give them to a new task. In `asyncio`:
`await run.say(...)`.

| `code`, of a conversation or a line | When | What to do |
| --- | --- | --- |
| `conversations_not_held` | the agent lacks `conversations=True` | add it; `live` asks the owner again |
| `conversation_unknown` | erased, past 30 days or the company's shorter period, or another's; with an old key too | begin a new one |
| `conversation_busy` (`Busy`) | a task of it has not ended | wait for it, answer it or stop it |
| `key_used` | the key stands for other words, or another conversation | take a new key |
| `task_ended` | `say` on an ended task | give the line to a new task |
| `too_many_said` | a 21st line | wait for the end, give a new task |
| `gone` (`JayError`) | `output` of an erased task, or seven days after its end (the company's period, if shorter) | nothing is left to read |

## The report as a file

```python
from dataclasses import dataclass
from pathlib import Path
from tempfile import mkdtemp

from jay_sdk import Agent
from jay_sdk.abilities import reports
from jay_sdk.testing import FakeJay, gives, makes_report


@dataclass
class Done:
    made: bool


reporter = Agent(
    "week-reporter",
    description="Writes the week's report.",
    instructions="Write the week's report.",
    tools=[reports],
    output=Done,
)

jay = FakeJay().script([makes_report("Week 12"), gives(Done(True))])
run = jay.agents.run(reporter, "Write it").wait()  # the report is there once it has ended
folder = Path(mkdtemp())
for file in run.files:
    print(file.save(folder))  # a folder takes it under its own name
```

`run.files` holds this task's newest report, and is empty while none could be sent. `file.save(path,
format="pdf", lang=None)` takes `pdf`, `docx` or `pptx`, in `tr` or `en`. Where `lang` is left out
it is that of the person the task was asked for, or for a server's task of the person who
answers for the agent in Jay. The file is made when you ask, which takes a few seconds to a
minute, one at a time; a file that is there is replaced (a link there is replaced by the file, what it led to is
left alone), and a download that breaks leaves it as it was. One that is killed may leave a
hidden `.tmp` file beside it, which is yours to delete. It
raises `OSError` where the path cannot be written, `JayError` (see its `code`) where Jay gives
no file.

## A task that waits, in a scheduled job

For `live`, beside a `serve.py` that holds `planner` and is running: the job begins the task
and ends, and the next one looks. The job and `serve.py` need
[a pairing each](pairing.md#pair-a-server). A day's key gives that day's task back, also after
a deploy which changed the agent: for a try by the new agent take a new key, say
`plan:<date>:2`.

```python
from datetime import date
from pathlib import Path

from jay_sdk import Jay
from serve import planner


def morning(jay: Jay, kept: Path = Path("task-id")) -> None:
    if kept.exists():
        run = jay.agents.get(kept.read_text())
        if run.state == "done":
            print(run.output)  # found by its id: plain data
        elif run.state in ("not_met", "failed", "stopped"):
            print(f"the task {run.id} ended {run.state} {run.reason or ''}")  # tell somebody
        else:
            return  # going on, or waiting for a person
    key = f"plan:{date.today()}"
    kept.write_text(jay.agents.run(planner, "Plan next week's maintenance", key=key).id)


if __name__ == "__main__":
    morning(Jay())
```

## Try an agent with no Jay

`FakeJay` plays an `Agent` object, never a slug: a program under test takes the agent as a
parameter, or passes the object. `pytest` does not come with the package.

**A green trial is no proof of the agent.** Rows reach your functions as the script writes them
(write a `Decimal` and a `date` where Jay would give one) and no figure of a result is judged.
Nor can a trial tell whether the model reads the skill, calls your functions or words a result
that the second reading takes; whether your columns, approved queries and abilities are there
(`reports` needs real data); when a real task waits, and at which step a `say` lands; or that
`serve` loads your files and a task waits through its restart.

```python
from jay_sdk.testing import FakeJay, asks, calls, gives, reads, replies

jay = FakeJay().script(
    [
        reads([{"number": "A-1", "hours": 6}]),  # what `data` gives it
        calls(hours_needed, orders=[{"number": "A-1", "hours": Decimal(6)}]),  # as written
        asks("Which day?", why="Line L1 has no free day"),
        replies("Monday"),
        gives(Plan([], open_orders=1, total_hours=Decimal(6), load=Decimal(19), late=0)),
    ]
)
run = jay.agents.run(planner, "Plan next week's maintenance")
assert run.output.open_orders == 1
```

The steps are played in order; their type, for a helper of your own, is `ScriptStep`. Your
functions, hooks and checks really run. A result that does not hold is [sent back](#checks) as
Jay sends it, and a script that ends on one that does not hold ends the task `not_met`.
`run.transcript()` shows what was said for each. An `ask_first` function waits for
`replies(True)`, or `replies(False)`: it does not run. To play a program that ended while its
task waited, leave `replies` out: the task waits when `run` returns, and `jay.agents.get(run.id)`
and `run.answer` play on. `no_answer()` lets a question lapse. `costs("0.50")` uses money, and at
`Limits(usd=...)` the task waits for more. The limits on steps and questions hold, and the [sizes](#sizes); a
question over the limit is the script's mistake and fails the test. A `Work` is filled from the
steps played; where the agent has two roles, say whom it asks:
`asks("Safe?", why="Line L1 has no free day", to="role:quality")`. `reads(rows, queries=True)`
says that approved queries were read, where the agent may do both. A result over 256 KB, or
with a key over 200 characters, is not taken and costs no round: the agent is told, and
gives its result again. The one thing a trial tells of figures is a number that your function
only gave back as it was given it. A step nobody expects fails the test.

A program that begins several tasks itself gives `script` each task's steps, in the order the
tasks are begun (with one list, every task plays it):

```python
from dataclasses import dataclass

from jay_sdk import Agent
from jay_sdk.testing import FakeJay, gives


@dataclass
class Lead:
    supplier: str


chooser = Agent("chooser", description="Names one.", instructions="Name one.", output=Lead)
jay = FakeJay().script([gives(Lead("Acme"))], [gives(Lead("Borealis"))])
asked = ["Who is latest?", "And after them?"]  # your program's two tasks
named = [jay.agents.run(chooser, words).output.supplier for words in asked]
assert named == ["Acme", "Borealis"]
```

Where the agent has skills, abilities or `done_when`, the script says what Jay would do:
`reads_skill(name)`; `uses(ability, rows)` with the rows it gives, which are yours; and after
`gives`, `judges(...)`, a verdict for each line (`"holds"`, `"not"`, `"cannot_tell"`) or
`"not_read"` alone. No model is asked, so a `gives` that reaches the second reading needs its
`judges`. A script whose `reads_skill`, `uses` or `judges` names what the agent does not declare
fails before it starts.

```python
from dataclasses import dataclass
from decimal import Decimal

from jay_sdk import Agent, Worked
from jay_sdk.abilities import data, forecast
from jay_sdk.testing import FakeJay, gives, judges, reads_skill, uses


@dataclass
class Load:
    line: str
    hours: Worked[Decimal]


weekly = Agent(
    "weekly-load",
    description="Says which line is over its hours next week.",
    instructions="Say which line is over its hours next week.",
    model="fast",
    effort="low",
    skills="skills",  # skills/weekly-count/SKILL.md beside this file
    done_when=["The line is named with its hours"],
    tools=[data, forecast],
    output=Load,
)

jay = FakeJay().script(
    [
        reads_skill("weekly-count"),
        uses(forecast, [{"line": "L1", "hours": Decimal(46)}]),
        gives(Load("L1", Decimal(0))),
        judges("not"),
        gives(Load("L1", Decimal(46))),
        judges("holds"),
    ]
)
run = jay.agents.run(weekly, "Which line is over next week?")
assert run.output.hours == 46
```

An `assert` inside a function fails your test; any other error of one
does not: the agent hears that the tool failed, so look at `run.transcript()`. An `assert` in
`before_tool` holds the call, as with `serve`, and fails no test.

## What to tell an agent's writer

- Jay tells the agent today's date.
- Have it ask `data` for a total instead of adding up. Mark `Worked[...]` what it adds up all
  the same, and its own words, today's date too.
- A number that the agent gave to a function and got back under the same name is not the
  function's. One saved by one function and read back by another is taken as the function's,
  so a function that hands out what an agent stored says so.
- A number that your function returned is taken, and shown as your function's; one that is
  only in a person's answer is not found.
- A small number is found when the row that holds it is named in the same object, spelled as
  the read gave it: the name, the code or the number.
- Let the read give that name in a column beside the count.
- Everything else in that object that is a text, a date or a number of 10 and over is asked of
  the same row: mark what is the agent's own `Worked`.
- A function may be called twice after a fault.
- A task ends if the rights of the one it reads for change, wider or narrower.
- Keep nothing in your functions from one person's call for another's.
- What an agent reads goes to the model's provider the company chose.
