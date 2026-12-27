# A tracked Power Automate flow

**Never tried on a Power Automate account.** The connector file was checked against Jay's
contract only; the steps below follow Microsoft's documentation. Try them with a test key
before you rely on them.

Jay's address is `https://api.labsjidai.com`; the report key is made in Jay.
A custom connector needs a premium Power Automate licence.

## The connector

1. In `connector.swagger.json`, put Jay's host name (no `https://`, no path) in `host`.
2. In Power Automate, make a custom connector with **Import an OpenAPI file** and choose it.
3. When you make a connection, type `Bearer ` and then your report key. The key lives in the
   connection, never in the flow.

## The flow

Keep the action names below: the expressions use them. `<program>` is `<project>__<program>`,
the one the key was made for. Every expression below (`workflow()`, `utcNow`, `equals`,
`true`, `actions`, `formatDateTime`) goes in through the expression editor, not typed as text.

1. **Trigger:** your own, such as Recurrence.
2. **Start run** (connector). `program`: `<program>`. `run_id`: type
   `pa-`, then insert the expression `workflow()['run']['name']` (code view shows
   `pa-@{workflow()['run']['name']}`). `started_at`: `utcNow('yyyy-MM-ddTHH:mm:ssZ')`.
   In the **Settings** of this action and of every **End run** below, set **Retry policy** to
   **None**: with the default one, a Jay that does not answer can hold your flow back for a
   long time.
3. **Condition:** left side `equals(body('Start_run')?['stopped'], true)`, **is equal to**,
   right side the expression `true`. Typed as text it may be compared as a word, and a stop
   would never be obeyed.
   In its **Run after**, choose **Is successful**, **Has failed** and **Has timed out**, so
   that the flow goes on when Jay does not answer.
4. In **True** only:
   - **End run**, renamed `End stopped`: `outcome` `stopped`, the same `program` and
     `run_id`, `ended_at` `utcNow('yyyy-MM-ddTHH:mm:ssZ')`.
   - **Terminate**, status **Cancelled**, with **Run after** all of successful, failed and
     timed out. Leave **False** empty.
5. After the Condition, a **Scope** named `Work` with your own actions.
6. After the Scope, two branches, each an **End run** with the same `program` and `run_id`,
   `started_at` `formatDateTime(actions('Start_run')?['startTime'], 'yyyy-MM-ddTHH:mm:ssZ')`
   and `ended_at` `utcNow('yyyy-MM-ddTHH:mm:ssZ')`:
   - `End succeeded`, `outcome` `succeeded`, run after `Work` **Is successful**.
     Then a **Compose** with **Run after** all of successful, failed and timed out, so that
     a Jay that does not answer does not mark your flow failed.
   - `End failed`, `outcome` `failed`, run after `Work` **Has failed** and **Has timed out**.
     Then **Terminate**, status **Failed**, with **Run after** all of them, so that the
     flow's history still says it failed.

## Check that a stop works

Before you rely on the flow: stop the program in Jay and run the flow once. It must end as
**Cancelled** with no work done. Then start the program again in Jay.

## What it does not do

- A call that gets no answer can hold the flow for up to 2 minutes (Power Automate's own
  limit for a request).
- A cancelled run sends no end. Jay shows a run that never ended.
- It remembers no stop: if Jay does not answer, the work runs.
- A flow that runs longer than 7 days: leave `started_at` out of the ends, or Jay refuses them.
