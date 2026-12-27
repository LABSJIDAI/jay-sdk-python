# A tracked n8n workflow

`workflow.json` starts on a schedule, tells Jay that a run began, does your work and tells Jay
how it ended. If Jay asks it to stop, it ends the run as `stopped` and does no work.

Jay's address is `https://api.labsjidai.com`; the report key is made in Jay.

Tried with n8n 2.50.20 against a local stand-in for Jay. Never run against Jay itself.

## Set up

1. Import `workflow.json`.
2. Make a **Header Auth** credential: name `Authorization`, value `Bearer ` and then your
   report key. Choose it in the four nodes that call Jay. Never put the key in the workflow.
3. In **Set up**, give `host` (the host name of Jay's address, `api.labsjidai.com` unless you were given another: no
   `https://`, no path; the workflow calls it over https only) and `program`
   (`<project>__<program>`, the one the key was made for).
4. Put your work where **Your work** is. Set **Schedule** as you like, and activate.
5. After the first run, look in Jay: a wrong address or key does not stop the workflow, so it
   shows only as a run that is not there.

## Keep these as they are

- **Your work** is one node, with **On Error: Continue (using error output)** and **Always
  Output Data** (without it, work that returns no items sends no end). A node you put in its
  place has neither until you set it, and keeps the name, which **End: succeeded** reads.
- For several steps, put them in a sub-workflow and call it from **Your work**.
- On a failure **End: failed** tells Jay, then **Stop: failed** turns the execution red, so
  that your error workflow runs (n8n runs it for automatic executions, not manual ones).
  **End: succeeded** does not run then. If you move it above **End: failed** on the canvas, it
  runs first, and it says `failed` too.
- **Go on** gives your work one empty item, never Jay's answer or the error of having none.
  If you put another trigger in place of **Schedule**, read its data with
  `$('<trigger>').all()`.
- A stop is `stopped` in a 200 answer to **Start run**, and nothing else.
- **Start run** and the ends use **On Error: Continue**, **Never Error**, the **JSON**
  response format, a 5 second timeout and follow no redirect. So Jay being away never stops
  your work.

## What it does not do

- A run that n8n cannot finish (n8n killed, the execution cancelled or timed out, a node of
  your own with no error output failing) sends no end. Jay shows a run that never ended.
- A call is sent once. It remembers no stop: if Jay does not answer, the work runs.
- A run longer than 7 days: remove `started_at` from the two ends' bodies, or Jay refuses them.
