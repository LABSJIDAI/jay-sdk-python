# Changelog

## 0.1.0 (2026-12-27)

The first version. It works with a company's Jay: see the [README](README.md).

- `Jay()` and the `jay` command know Jay's address; `base_url` or `JAY_BASE_URL` sets another.
- `Jay.ask`: a question nobody prepared, with words only where every figure was found;
  `progress`, `rows`, `cancel`; `AsyncAnswer`; `FakeJay.answers`.
- `Jay.query` and `Jay.queries`: checked rows from a query the company approved, for a paired
  machine; `AsyncJay`; `FakeJay(answers=...)`.
- `Jay.track`: report that a run of a program started and ended, with a note and a cost.
- `Stopped` is raised before the work when Jay asks the program to stop: a 200 that names the run.
- A call to Jay that is late is cut off: it leaves no thread and no connection behind.
- A block that does not reach its end is `failed`; a cost that is none is left out with a warning.
- While Jay is away, reports wait on disk and a stop holds (`state_dir`, `JAY_STATE_DIR`).
- `jay_sdk.testing.FakeJay`: a program's tests with no key and no network.
- `FakeJay(part=[...], sample=[...])`: a read that is not whole, and one of made-up rows.
- The `jay` command (`jay-sdk[cli]`): `login`, `machine code`, `machine enroll`, `doctor`.
- Tools: `Jay.serve` and `Jay.stop` run your `@tool` functions at Jay's call, `jay dev` and
  `jay call` try them from a laptop, and `FakeJay.call` runs one in a test.
- Agents, declared and served: `Agent`, `Limits`, `TryAgain`, `Worked`, `Percent`, `Places`,
  `jay_sdk.abilities` and `serve(agents=[...])`.
- Tasks: `Jay.agents.run` and `get`, `AgentRun` (events, wait, answer, stop, transcript,
  output), `NotMet`, `RunStopped`; the same on `AsyncJay`.
- An agent's `model` and `effort`, `skills`, `done_when`, its hooks and Jay's
  finished work (`forecast`, `explain`, `production`, `reports`, `cash`, `margin`, `stock`).
- `FakeJay.script`, one task's steps or several tasks', with `calls`, `reads`, `reads_skill`,
  `uses`, `asks`, `replies`, `gives` and `judges`; `jay init --agent`;
  `jay dev` shows a task's steps, asks what the agent asks and watches its instructions.
- Conversations (`Jay.agents.conversation`, `Conversation`), a line said to a task at work
  (`AgentRun.say`), and a task's report as a file (`AgentRun.files`, `File.save`); `run.anew`,
  `run.said_unread`; the same in `FakeJay`, with the steps `anew` and `makes_report`.
