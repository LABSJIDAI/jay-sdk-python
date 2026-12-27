# The HTTP calls

A program that is not Python can read a query (below, "Read a query"), ask a question ("Ask a
question") and tell Jay about
a run with two HTTP calls: one when it starts, one when it ends. (Serving tools takes the
Python package; its calls are in [`contract/calls.json`](../contract/calls.json).) The exact contract of the
run's two calls is [`contract/sdk-v1.json`](../contract/sdk-v1.json).

Jay's address is `https://api.labsjidai.com`; `JAY_BASE_URL` sets another one, where Jidai Labs
gave you one. The report key (`JAY_REPORT_KEY`) is made in Jay.

## Read a query

Reading takes a paired machine, not a report key. The contracts are
[`contract/access.json`](../contract/access.json) and
[`contract/query.json`](../contract/query.json).

A token lasts ten minutes. It is bought with an EdDSA (Ed25519) JWT signed with the machine's
key, which the Python package does by itself. In another language your JWT library does it:
`iss` and `sub` are the machine's id, `aud` the pairing's audience, `jti` new each time, `exp`
at most 60 seconds after `iat`; `copy` is 22 characters of `A-Z a-z 0-9 _ -`, new for each
running program.

This script does it beside curl. It needs `pip install cryptography`, reads the file that
`jay login` or `jay machine enroll` wrote, and prints the pairing's address and a token. Save it as `jay_token.py`:

```python
import base64, json, os, secrets, sys, time, urllib.request

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


with open(sys.argv[1]) as file:
    pairing = json.load(file)
key = Ed25519PrivateKey.from_private_bytes(base64.urlsafe_b64decode(pairing["private"] + "="))
machine, now = pairing["machine_id"], int(time.time())
claims = {
    "iss": machine,
    "sub": machine,
    "aud": pairing["audience"],
    "jti": b64(secrets.token_bytes(16)),
    "iat": now,
    "exp": now + 60,
}
signed = ".".join(
    b64(json.dumps(part).encode()) for part in ({"alg": "EdDSA", "typ": "JWT"}, claims)
)
body = {
    "assertion": signed + "." + b64(key.sign(signed.encode())),
    "copy": b64(secrets.token_bytes(16)),
}
request = urllib.request.Request(
    pairing["address"] + "/sdk/v1/token",  # where this pairing was made, and nowhere else
    json.dumps(body).encode(),
    {"Content-Type": "application/json", "User-Agent": "my-program/1.0"},
)
with urllib.request.urlopen(request) as answer:
    print(pairing["address"], json.load(answer)["token"])
```

The pairing's file is in `~/.local/state/jay/machines/`
([Laptops and servers](pairing.md), "Where the keys are"):

```shell
set -- $(python3 jay_token.py ~/.local/state/jay/machines/*/*.json)  # one pairing
export JAY_URL="$1" JAY_TOKEN="$2"  # a token goes to its pairing's own address, never another
```

Then read, and end the copy. `-H @-` keeps the token out of the list of processes:

```shell
auth() { printf 'Authorization: Bearer %s\n' "$JAY_TOKEN"; }

auth | curl -sS -H @- "$JAY_URL/sdk/v1/queries"

auth | curl -sS -H @- -H 'Content-Type: application/json' \
  -d '{"params": {"due_before": "2026-12-31"}}' \
  "$JAY_URL/sdk/v1/queries/open_orders/read"

auth | curl -sS -H @- -X POST "$JAY_URL/sdk/v1/leave"
```

`open_orders` and `due_before` stand for a key and a parameter the list gave. A person on
several projects adds `-H 'Jay-Project: <slug or id>'`. A date is `YYYY-MM-DD`; a decimal is
text or a number. The answer's `rows` are lists in the order of `columns`; money and decimals
are text. A source read over SOAP loses one difference: an empty cell comes as `null` or as
an empty text, and which it was cannot be known. **Look at `whole`:** where it is `false`, `why_part` says why and the rows are not
all. If `next` is not null, send the same body with `"after": <next>`.

## Ask a question

The contract is [`contract/runs.json`](../contract/runs.json); the token is the one above. A
question is 1 to 2,000 characters. `Idempotency-Key` is 1 to 64 of `A-Z a-z 0-9 . _ : -`: the
same key with the same question finds the run that is there and costs nothing, for at least 24
hours. A night's program uses its name and the date.

```shell
auth() { printf 'Authorization: Bearer %s\n' "$JAY_TOKEN"; }

RUN="$(auth | curl -sS -H @- -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: late-orders:2026-12-25' \
  -d '{"question": "How many orders are late this week?"}' \
  "$JAY_URL/sdk/v1/runs" | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')"

# ask again while `outcome` is "pending"; `seen` is the `number` of the last step you have
auth | curl -sS -H @- "$JAY_URL/sdk/v1/runs/$RUN?wait=25&seen=0"

# one set of the rows the answer read, where `sets` names it
auth | curl -sS -H @- "$JAY_URL/sdk/v1/runs/$RUN/rows?set=1"

auth | curl -sS -H @- -X POST "$JAY_URL/sdk/v1/leave"
```

**Look at `outcome` before you use `answer`.** `answered`: each figure was found in what Jay
read. The words of any other are not checked:

- `unverified`: a figure was not found in what Jay read.
- `no_evidence`: Jay read nothing the answer rests on.
- `approval_required`: a person has to approve in Jay.
- `refused`: no answer and no rows; `kinds` names the data that may not go to this project.
- `cancelled`, `failed`, or one you do not know: no answer; `code` says why.

Rows come as a query's do (`whole`, `why_part`, `next`, which goes back as `&after=`).
`POST /sdk/v1/runs/<id>/cancel` asks a run to stop. A lost line or a 502 is safe to ask again,
the `POST` too, with the same key.

## The run's calls

Both are `POST` with a JSON body of at most 8192 bytes and these headers:

```
Authorization: Bearer <report key>
Content-Type: application/json
User-Agent: <your program's name and version>
```

Send a `User-Agent` that names your program: some calls without one are refused.

`<program>` is `<project>__<program>`, the one the key was made for.

### Start: `POST /sdk/v1/programs/<program>/runs`

```json
{"run_id": "invoices-7f3a9c2e51b04d68", "started_at": "2026-12-24T02:00:00Z"}
```

The answer is `{"run_id": "...", "stopped": false}`.

**If a 200 answer has `stopped: true`, do not do the work.** End the run as `stopped`. Any
other status, an answer without `stopped`, or no answer is not a stop: do the work.

Send the start as well as the end: a stop is heard in the start's answer alone.

### End: `POST /sdk/v1/programs/<program>/runs/<run_id>/end`

```json
{"outcome": "succeeded", "started_at": "2026-12-24T02:00:00Z",
 "ended_at": "2026-12-24T02:05:00Z", "told": {"note": "invoices sent", "cost_usd": "0.42"}}
```

`outcome` is `succeeded`, `stopped` (the work ended because Jay asked) or `failed`. Any other
word of 1 to 32 of `a-z` and `_` counts as a failure; anything else is refused
(`invalid_report`). `told` may be left out. A note is for people: no customer
data. The answer is `{"run_id": "...", "outcome": "..."}`.

## Run ids and times

- `run_id` is new for every run: 1 to 128 of `A-Z a-z 0-9 . _ : -`, beginning with a letter
  or digit. The same id sent again is the same run.
- Times carry an offset, such as `Z`. Send them, so that a call sent again is still the same.
- **Seven days.** A start's `started_at`, or an end's `ended_at`, more than 7 days old is
  refused (`too_old`). An end's `started_at` is measured from that end's `ended_at`, not from
  today: more than 7 days before it is refused too. For work that long, leave `started_at`
  out of the end.

## Jay must never stop your program

Only `stopped: true` in a 200 answer to a start asks it to. No answer, 500 and 503 are faults, not
refusals: go on with the work. Give each call a short timeout (the examples use 5 seconds).
You may send the same call again, with the same `run_id` and times. The examples send each
call once, so an end that did not get through leaves a run that never ended.

A program using these calls remembers no stop: if Jay does not answer, it works, also when
the last answer said stop. (The Python package remembers it.)

## Refusals

A refusal is `{"code": "...", "message": "..."}`. Choose by `code`, count one you do not
know as a failure, and keep `message` for your log. Every answer carries `X-Request-Id`.

| Status | `code` | What to do |
| --- | --- | --- |
| 401 | `unauthenticated` | Send the key as `Authorization: Bearer <key>`. |
| 401 | `key_revoked`, `key_expired` | Make a new key in Jay. |
| 403 | `sdk_off` | The company's own programs are turned off in Jay. |
| 404 | `program_unknown` | Name the program the key was made for. It may take no reports any more. |
| 409 | `run_ended` | Use a new `run_id` for each run. An end sent again is taken within 60 minutes of the one kept. |
| 413 | `payload_too_large` | Keep the body within 8192 bytes. |
| 422 | `invalid_report` | Fix the body or the `run_id`. |
| 422 | `too_old` | See "Seven days" above. |
| 429 | `too_many_requests` | At most 60 calls a minute with one key. Wait `Retry-After` seconds. |
| 429 | `too_many_runs` | At most 2000 new runs of one program in one environment in 24 hours. Wait `Retry-After` seconds. |
| 500 | `internal_error` | A fault, not a refusal: go on. |
| 503 | `unavailable` | A fault, not a refusal: go on. |

## curl

Save as `report.sh`, set `JAY_REPORT_KEY`, run `sh report.sh`. Then put
your own program's name and your own work in. curl 7.55 or newer. A script that is killed
sends no end.

```sh
#!/bin/sh
program="finance__night-invoices" # yours, as the key was made for

work() {
  echo "working" # your own work
}

# Prints Jay's answer; prints nothing if there is none. Never fails the script.
jay() {
  base="${JAY_BASE_URL:-https://api.labsjidai.com}" # JAY_BASE_URL sets another address
  case "$base" in
    *@*) echo "jay: JAY_BASE_URL has an @ in it; nothing sent" >&2; return 0 ;;
    https://* | http://localhost:* | http://127.0.0.1:*) ;;
    *) echo "jay: JAY_BASE_URL is not an https address; nothing sent" >&2; return 0 ;;
  esac
  # The key goes in through a pipe, so that it is not in the list of processes.
  answer=$(printf 'Authorization: Bearer %s\n' "${JAY_REPORT_KEY:-}" |
    curl -sS --max-time 5 --noproxy localhost,127.0.0.1 -H @- -H 'Content-Type: application/json' \
      -A 'night-invoices/1.0' -w '\n%{http_code}' -d "$2" "${base%/}$1") || return 0
  code=$(printf '%s\n' "$answer" | tail -n 1)
  answer=$(printf '%s\n' "$answer" | sed '$d')
  # Only a 200 is Jay's answer; anything else never asks the script to stop.
  if [ "$code" != 200 ]; then
    echo "jay: not reported, status $code $(printf '%s' "$answer" |
      sed -n 's/.*"code" *: *"\([a-z_]*\)".*/\1/p')" >&2
    return 0
  fi
  printf '%s' "$answer"
}

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

run_id="$(date -u +%Y%m%dT%H%M%SZ)-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
started=$(now)
runs="/sdk/v1/programs/$program/runs"

end() {
  jay "$runs/$run_id/end" \
    "{\"outcome\":\"$1\",\"started_at\":\"$started\",\"ended_at\":\"$(now)\"}" >/dev/null
}

reply=$(jay "$runs" "{\"run_id\":\"$run_id\",\"started_at\":\"$started\"}")
if printf '%s' "$reply" | grep -q '"stopped" *: *true'; then
  echo "jay: asked to stop, not running" >&2
  end stopped
  exit 0
fi

# In a subshell of its own, so that `set -e` holds inside the work. It is off outside, so
# that a failed work still reaches its end.
set +e
(set -e; work)
work_status=$?
if [ "$work_status" -eq 0 ]; then end succeeded; else end failed; fi
exit "$work_status"
```

## PowerShell

For Windows PowerShell 5.1 and PowerShell 7. Save as `report.ps1`, set
`$env:JAY_REPORT_KEY`, run `.\report.ps1`.

```powershell
$ErrorActionPreference = 'Stop' # so that a failing cmdlet in your work counts as a failure
$program = 'finance__night-invoices' # yours, as the key was made for

function Invoke-Work {
    Write-Output "working" # your own work; for a program you call, check $LASTEXITCODE and throw
}

# Windows PowerShell 5.1 may have a fixed list of TLS versions without 1.2. The list is your
# work's too, so it is only added to, and SystemDefault (0) is left as it is.
try {
    $tls = [Net.ServicePointManager]::SecurityProtocol
    if ([int]$tls -ne 0 -and -not ($tls -band [Net.SecurityProtocolType]::Tls12)) {
        [Net.ServicePointManager]::SecurityProtocol = $tls -bor [Net.SecurityProtocolType]::Tls12
    }
} catch { }

# Returns Jay's answer, or nothing. Never fails the script.
function Send-Jay($Path, $Body) {
    $client = $null
    try {
        $base = "$env:JAY_BASE_URL".Trim()
        if (-not $base) { $base = 'https://api.labsjidai.com' } # JAY_BASE_URL sets another address
        $base = $base.TrimEnd('/')
        if ($base.Contains('@') -or
            $base -notmatch '^(https://|http://(localhost|127\.0\.0\.1):\d+$)') {
            Write-Warning 'jay: JAY_BASE_URL is not an https address; nothing sent'
            return
        }
        # Not Invoke-WebRequest: before 7.4 it waits without end for an answer that stalls.
        Add-Type -AssemblyName System.Net.Http
        $handler = New-Object Net.Http.HttpClientHandler
        $handler.AllowAutoRedirect = $false
        $client = New-Object Net.Http.HttpClient $handler
        $client.Timeout = [TimeSpan]::FromSeconds(5) # the whole call, its answer too
        $request = New-Object Net.Http.HttpRequestMessage ([Net.Http.HttpMethod]::Post), "$base$Path"
        $request.Headers.Add('User-Agent', 'night-invoices/1.0')
        $request.Headers.Add('Authorization', "Bearer $env:JAY_REPORT_KEY")
        $request.Content = New-Object Net.Http.StringContent `
            ($Body | ConvertTo-Json -Compress), ([Text.Encoding]::UTF8), 'application/json'
        $response = $client.SendAsync($request).GetAwaiter().GetResult()
        $text = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        $status = [int]$response.StatusCode
        if ($status -eq 200) { return $text | ConvertFrom-Json }
        $code = ''
        # Jay's own word for a refusal, where there is one
        try { $code = ($text | ConvertFrom-Json).code } catch { }
        Write-Warning "jay: not reported, status $status $code"
    } catch {
        # The name alone: an error's text may hold what must not be in a log.
        Write-Warning "jay: not reported ($($_.Exception.GetBaseException().GetType().Name))"
    } finally {
        if ($client) { $client.Dispose() }
    }
}

function Get-Now {
    [DateTime]::UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture)
}

$runId = 'ps-' + [guid]::NewGuid().ToString('N')
$started = Get-Now
$runs = "/sdk/v1/programs/$program/runs"

function Send-End($Outcome) {
    $null = Send-Jay "$runs/$runId/end" @{ outcome = $Outcome; started_at = $started; ended_at = Get-Now }
}

$answer = Send-Jay $runs @{ run_id = $runId; started_at = $started }
$stopped = $false
# Inside a try: under Set-StrictMode, reading what is not there throws. That is no stop.
try { $stopped = $answer.stopped -is [bool] -and $answer.stopped } catch { }
if ($stopped) {
    Write-Warning 'jay: asked to stop, not running'
    Send-End 'stopped'
    exit 0
}

$outcome = 'failed'
try {
    Invoke-Work
    $outcome = 'succeeded'
} finally {
    Send-End $outcome
}
```

## C#

.NET 6 or newer. Make a console program (`dotnet new console -n report`), put this in its
`Program.cs`, set `JAY_REPORT_KEY`, run `dotnet run`. A process that is
killed, by Ctrl+C too, sends no end.

```csharp
using System.Globalization;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;

const string ProgramName = "finance__night-invoices"; // yours, as the key was made for

using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false })
{
    Timeout = TimeSpan.FromSeconds(5),
};
http.DefaultRequestHeaders.UserAgent.ParseAdd("night-invoices/1.0");

static string Now() =>
    DateTime.UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture);

// True only if Jay's answer says stopped. Never throws.
async Task<bool> Send(string path, object body)
{
    try
    {
        var address = Environment.GetEnvironmentVariable("JAY_BASE_URL")?.Trim();
        if (string.IsNullOrEmpty(address))
            address = "https://api.labsjidai.com"; // JAY_BASE_URL sets another address
        var url = new Uri(address.TrimEnd('/') + path);
        if (url.Scheme != Uri.UriSchemeHttps && !url.IsLoopback)
        {
            Console.Error.WriteLine("jay: JAY_BASE_URL is not an https address; nothing sent");
            return false;
        }
        using var request = new HttpRequestMessage(HttpMethod.Post, url)
        {
            Content = new StringContent(
                JsonSerializer.Serialize(body), Encoding.UTF8, "application/json"),
        };
        request.Headers.Authorization = new AuthenticationHeaderValue(
            "Bearer", Environment.GetEnvironmentVariable("JAY_REPORT_KEY"));
        using var response = await http.SendAsync(request);
        using var answer = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
        var root = answer.RootElement;
        if (!response.IsSuccessStatusCode)
        {
            var code = root.TryGetProperty("code", out var c) ? c.ToString() : "";
            Console.Error.WriteLine($"jay: not reported, status {(int)response.StatusCode} {code}");
        }
        return (int)response.StatusCode == 200
            && root.TryGetProperty("stopped", out var stop) && stop.ValueKind == JsonValueKind.True;
    }
    catch (Exception failure)
    {
        // The name alone: an error's text may hold what must not be in a log.
        Console.Error.WriteLine($"jay: not reported ({failure.GetType().Name})");
        return false;
    }
}

var runId = "cs-" + Guid.NewGuid().ToString("N");
var started = Now();
var runs = $"/sdk/v1/programs/{ProgramName}/runs";

Task End(string outcome) =>
    Send($"{runs}/{runId}/end", new { outcome, started_at = started, ended_at = Now() });

if (await Send(runs, new { run_id = runId, started_at = started }))
{
    Console.Error.WriteLine("jay: asked to stop, not running");
    await End("stopped");
    return;
}

var outcome = "failed";
try
{
    await Work();
    outcome = "succeeded";
}
finally
{
    await End(outcome);
}

static Task Work()
{
    Console.WriteLine("working"); // your own work
    return Task.CompletedTask;
}
```
