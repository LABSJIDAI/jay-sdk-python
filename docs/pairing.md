# Laptops and servers

Every command knows Jay's address, `https://api.labsjidai.com`, and says which one it uses;
`JAY_BASE_URL` sets another. Set it only to an address Jidai Labs gave you: whatever stands there
is given your sign-in tokens and your pairing. A pairing works at the address it was made at, and
is not sent to another. No command takes a code, a key or a token as an argument. A command ends
with 0 when done, 1 when Jay or the sign-in refused or gave no answer, 2 when it was used or set up wrongly, and 130 after Ctrl-C.

## Sign in from your laptop

```sh
jay login               # or: jay login --name work-laptop
```

Your browser opens at the sign-in server Jay names, and you sign in there. The answer comes
back to this machine alone (`127.0.0.1`), within five minutes. The laptop then gets a key
pair of its own, and Jay is given the public half. The pairing is for `test`, lasts 30 days
(on a laptop `test` does not mean made-up rows: you read the company's rows you may see)
and needs you to be on a project: somebody of your company adds you to one in Jay, the owner
included. You have at most five paired laptops. The command prints the pairing's name and
last day, the e-mail that signed in, and each of your projects with its company,
environment and state. Neither token of the sign-in is written or printed.

**Before anything is paired** the command says which account the browser signed in as and asks
`Is that you? [y/N]`; `jay machine code` asks too. Anything but `y` leaves nothing behind. Read
the address: the page the browser opened has its own address in the list of this computer's
processes, so another user of the same computer could finish the sign-in with an account of
their own, and this question is what tells you.

Somebody invited from outside a company signs in with the invited address, and joins the
project only when that company's owner has said yes. Until then the command says so (where
you have another project it pairs and says that one invitation still waits); run it again
afterwards.

Signing in again under the same name (the host's, unless you give `--name`) replaces that
pairing, and the command says so. On a machine with no browser nothing is paired; a server
is paired with a code instead.

## Pair a server

On your own laptop:

```sh
jay machine code --project billing --run      # reads, asks, gives tasks; also --live, --name build-box
jay machine code --project billing            # serves functions, reads nothing
```

You sign in once more. The code, and nothing else, is on standard output; it works once, for
ten minutes. `--name` gives the server's name; without it the server has the name it sends
when it enrols. No file is written.

A server is paired for one of two things. With `--run` (`run`) it reads, asks and gives agents
tasks, up to four copies at a time. Without it (`serve`) it serves functions (your tools and
agents), one copy at a time, and reads nothing: Jay refuses it the list of queries and every read,
whatever the owner has opened.

Without `--live` the server is for `test`, and a `test` server always gets made-up rows: it
stands for nobody. A `live` one gets the company's, so a server that is to read them is paired
with `--run --live`. A laptop gets what its person may see, else
made-up rows.

A code for `test` is made by the company's owner, by somebody on the project, or by whoever
manages the company's connections where the company lets them. For `--live` it is the owner,
or somebody on the project whom the owner has let; a colleague who sees only a part of the
company's data makes no live code.

On the server:

```sh
jay machine enroll      # asks for the code; a pipe works too
```

Run it as the user your program runs as, with the same `JAY_STATE_DIR` if you set one: a
program finds only its own user's key.

The server makes its own key pair and sends the public half with the code. It prints the
pairing's name, its last day and the key's fingerprint. **Every server waits until that
fingerprint is typed in Jay**, a `test` one too: for `live` by an owner of the company, for
`test` by whoever of the company may make its code. Somebody from an outside firm sends the
fingerprint to the company, and one of these types it; it is not a secret. It is typed on the
project's page under "The company’s tools" ("Şirketin araçları"), at the server that shows
"Waiting for approval" ("Onay bekliyor"), in the field "The four groups on the server’s screen"
("Sunucunun ekranındaki dört grup"). Three wrong tries close the
server. A server's pairing lasts a year, and closes after 90 days without a call. If Jay's
fingerprint differs from the server's own, the new key is removed and the command ends with 1.
If no answer arrives, run the command again with the same code.
A name given with `jay machine code --name` is the one Jay shows, and `jay doctor` shows it
beside the pairing's name here, which `JAY_MACHINE` takes.

A program that reads, asks or gives tasks needs a pairing made with `--run`; one that serves
functions needs one made without it. One machine that does both is paired twice, under two names (`jay machine
enroll --name box-serve`, then `--name box-run` with a code made with `--run`), and each
program says which it is: `JAY_MACHINE=box-serve python serve.py`, `JAY_MACHINE=box-run
python morning.py`.

A pairing that works stays until the next one does: the new key waits beside it (a file
ending in `.new`) and takes its place only when Jay's answer is in and right. This holds for
`jay login` too. From that moment your programs use the new key: enrolling a paired server
again stops it until the new fingerprint is typed. To Jay it is a new server: it takes one more
of the licence's places until the old one is closed there.

## Where the keys are

`machines/<the address's hash>/<name's hash>.json` in the state folder (`JAY_STATE_DIR`, else
`~/.local/state/jay`, `%LOCALAPPDATA%\Jay` on Windows): the private key, the pairing's id,
name, kind, last day, and for a server the public part of its code. The folders are mode 0700
and the file 0600, and one that others can read is refused. On Windows there are no such
modes, and your user profile folder is what guards the file. The private key never leaves the
machine. To pair again, run the command again.

A write that was killed can leave a `.tmp` file beside them, with a key in it and mode 0600; it
goes at a later write there, an hour or more after.

## Take a pairing off a machine

1. **Close the machine in Jay** (the project's page under "The company’s tools", "Şirketin
   araçları"; for your laptop, or ask whoever manages the company). That is what counts: from
   then on its key gets nothing, wherever a copy of it lies. A lost or stolen machine needs this
   and nothing else from you.
2. To take the key off the machine too, delete the folder `machines` in the state folder:
   `~/.local/state/jay/machines` on Linux and macOS, `%LOCALAPPDATA%\Jay\machines` on Windows,
   or `$JAY_STATE_DIR/machines`. It holds every pairing of that user; to drop one, delete the
   `.json` file that names it (`"name"`), and its `.new` if there is one. There is no command
   for this.

## When something is wrong

```sh
jay doctor              # or: jay doctor --name build-box, jay doctor --json
```

It checks, in this order, the address, TLS, this machine's clock, the pairing, whether Jay
takes the machine's proof, who you are, and each project with its licence and last day. It
stops at the first thing that is wrong and says what to do, and ends with 0 only when all is
well. A line that begins with `!!` is in order, and says that the rows you will read there are
made up. `--json` prints `{"ok": ..., "checks": [{"name", "ok", "code", "say"}]}`. With a report
key and no pairing it checks the address, TLS and the clock, and says that a program can
report; it does not send a run to try the key. It needs no extra to get that far.

The doctor's token is one to look with: it takes no copy's place, so the doctor can be run
while your program runs.

## When a call is refused

A command prints the sentence; a program gets a `JayError` whose `code` is beside it here.

| Jay says | Code | What to do, and who can |
| --- | --- | --- |
| no open project names you | `no_project` | Somebody of your company adds you to a project. Invited from outside: sign in with the invited address; your own firm needs a running licence with room for one more customer. |
| you are invited, the owner has not said yes | `invitation_waiting` | The inviting company's owner answers on the project's page. Then run the command again. |
| you are on no project by that name | `not_on_project` | Check the name; somebody of the company adds you. |
| several projects fit | `which_project` | Give one of the ids listed: `--project`, `Jay(project=...)` or `JAY_PROJECT`. |
| the project is closed | `project_closed` | It stays closed; use another project. |
| the SDK is switched off | `sdk_off` | Jidai Labs turns it on: the company's owner asks. |
| the licence has ended | `licence_ended` | The owner enters a new code from Jidai Labs. After the last day, paired `live` servers go on for 14 days; laptops, `test` servers and new pairings stop at once. A consulting firm's licence has no such days. |
| the company has stopped its programs | `stopped` | The owner lets them run again. |
| you may not pair for `live` | `environment_refused` | An owner of the company pairs it, or lets you once you are on the project. |
| you see only a part of the data | `limited_reach` | No live code from you: the owner makes it, or a colleague who sees all of it and may pair `live`. A running `live` server whose maker is narrowed waits, and goes on once the right is given back. |
| no place for one more server or project | `too_many_machines` | Whoever manages the company closes a server that is not used (a project frees its place when it has no person and no server), or Jidai Labs gives a larger licence. |
| you have five laptops paired | `too_many_laptops` | Sign in under a paired one's name, which replaces it, or whoever manages the company closes one. |
| the code is not taken | `code_refused` | Make a new code. It is also refused if, since it was made, its maker lost the right, the project closed, or the licence ended: if a new one is refused too, `jay machine code` says why. Five wrong tries end a code. |
| waiting for its fingerprint | `machine_waiting` | Type it in Jay (above). |
| this pairing was closed | `machine_closed` | Somebody who may pairs it again; for a person of an outside firm, the firm's licence has to run first. It was closed in Jay (by hand, or after three wrong fingerprints), replaced, past its last day or unused for 90 days; or whoever made its code may no longer pair it: taken off the project or gone, their last day passed, their firm's licence ended, or, for `live`, they now see only a part of the data. |
| Jay does not take this proof | `unauthenticated` | Sign in or pair again. |
| the sign-in is more than five minutes old | `sign_in_again` | Run the command again. |
| this machine was paired for the other | `action_refused` | A program that reads, asks or gives tasks needs a pairing made with `--run`; one that serves functions needs one made without it. |
| another copy is running | `another_copy` | Stop it, or pair a second time under another name. A copy's place is free 60 seconds after its last call. |
| this machine's clock is wrong | `clock_off` | Set the clock. |
| too many calls | `too_many_requests` | Wait a minute. |
| Jay cannot do this now | `unavailable` | Try later; if it stays, whoever runs Jay has not set up pairing. |

