"""The calls written for programs that are not Python, against the contract."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from server import CONTRACT, KEY, Call, Reply, Stub, check, good

from jay_sdk.testing import FakeJay

ROOT = Path(__file__).parents[2]
HTTP = ROOT / "docs" / "http.md"
N8N = ROOT / "examples" / "track_n8n" / "workflow.json"
CONNECTOR = ROOT / "examples" / "track_power_automate" / "connector.swagger.json"
FLOW = ROOT / "examples" / "track_power_automate" / "README.md"

START = "/sdk/v1/programs/{program}/runs"
END = "/sdk/v1/programs/{program}/runs/{run_id}/end"
SAMPLES = {"run_id": "n8n-abc123-41", "started_at": "2026-12-24T02:00:00+03:00",
           "ended_at": "2026-12-24T02:05:00Z"}  # fmt: skip


def _schema(path: str) -> dict[str, Any]:
    body = CONTRACT["paths"][path]["post"]["requestBody"]
    schema: dict[str, Any] = body["content"]["application/json"]["schema"]
    return schema


def _blocks(language: str) -> list[str]:
    text = HTTP.read_text(encoding="utf-8")
    return re.findall(rf"^```{language}\n(.*?)^```$", text, re.M | re.S)


def _nodes() -> dict[str, dict[str, Any]]:
    return {n["name"]: n for n in json.loads(N8N.read_text(encoding="utf-8"))["nodes"]}


def _next(name: str, output: int = 0) -> list[str]:
    links = json.loads(N8N.read_text(encoding="utf-8"))["connections"].get(name, {"main": []})
    outputs = links["main"]
    return [link["node"] for link in outputs[output]] if output < len(outputs) else []


def _body(node: dict[str, Any]) -> dict[str, Any]:
    """The node's body with each `{{ ... }}` filled by a sample of the field it names."""
    text = node["parameters"]["jsonBody"].removeprefix("=")
    text = text.replace("{{ $now.toUTC().toISO() }}", SAMPLES["ended_at"])
    either = "{{ $('Your work').all(1).length ? 'failed' : 'succeeded' }}"
    text = text.replace(either, "succeeded")  # "failed" if the work's error output got items
    filled = re.sub(r"\{\{.*?\.(\w+) \}\}", lambda m: SAMPLES[m[1]], text)
    body: dict[str, Any] = json.loads(filled)
    return body


def test_every_body_in_the_http_page_passes() -> None:
    bodies = [json.loads(block) for block in _blocks("json")]
    assert {"outcome" in body for body in bodies} == {True, False}
    for body in bodies:
        assert check(_schema(END if "outcome" in body else START), body, "body") == []


def test_the_n8n_bodies_pass_and_no_run_id_is_constant() -> None:
    nodes = _nodes()
    calls = [n for n in nodes.values() if n["type"] == "n8n-nodes-base.httpRequest"]
    assert len(calls) == 4
    for node in calls:
        body = _body(node)
        assert check(_schema(END if "outcome" in body else START), body, node["name"]) == []
        assert node["onError"] == "continueRegularOutput"
        assert node["parameters"]["options"]["timeout"] == 5000
        assert not node.get("retryOnFail")
    values = {
        a["name"]: a["value"] for a in nodes["Set up"]["parameters"]["assignments"]["assignments"]
    }
    assert values["run_id"] == "={{ 'n8n-' + $workflow.id + '-' + $execution.id }}"
    assert not re.search(r"jrp_|Bearer", N8N.read_text(encoding="utf-8"))


def test_the_n8n_calls_go_over_https_with_the_key_from_a_credential() -> None:
    nodes = _nodes()
    runs = (
        "=https://{{ $('Set up').first().json.host }}/sdk/v1/programs/"
        "{{ $('Set up').first().json.program }}/runs"
    )
    end = runs + "/{{ $('Set up').first().json.run_id }}/end"
    urls = {"Start run": runs, "End: stopped": end, "End: failed": end, "End: succeeded": end}
    for name, url in urls.items():
        parameters = nodes[name]["parameters"]
        assert (parameters["method"], parameters["url"]) == ("POST", url)
        assert parameters["authentication"] == "genericCredentialType"
        assert parameters["genericAuthType"] == "httpHeaderAuth"
        assert list(nodes[name]["credentials"]) == ["httpHeaderAuth"]
        assert parameters["options"]["redirect"]["redirect"]["followRedirects"] is False
    assert [_next(n) for n in ("Schedule", "Set up", "Start run")] == [
        ["Set up"], ["Start run"], ["Stopped?"]]  # fmt: skip


def test_the_n8n_flow_ends_on_a_stop_and_tells_both_ends() -> None:
    nodes = _nodes()
    [condition] = nodes["Stopped?"]["parameters"]["conditions"]["conditions"]
    assert (
        condition["leftValue"] == "={{ $json.statusCode === 200 && $json.body?.stopped === true }}"
    )
    assert _next("Stopped?", 0) == ["End: stopped"]
    assert _next("End: stopped") == []
    assert _next("Stopped?", 1) == ["Go on"]
    assert _next("Go on") == ["Your work"]  # the work never gets Jay's answer or its error
    assert _body(nodes["End: stopped"])["outcome"] == "stopped"
    work = nodes["Your work"]
    assert work["onError"] == "continueErrorOutput"
    assert work["alwaysOutputData"] is True  # no items would mean no end
    for output, outcome in enumerate(("succeeded", "failed")):
        [end] = _next("Your work", output)
        assert _body(nodes[end])["outcome"] == outcome
        assert nodes[end]["executeOnce"] is True
    # a node that always outputs runs both ends on a failure: both must then say failed
    assert ".all(1).length ? 'failed'" in nodes["End: succeeded"]["parameters"]["jsonBody"]
    assert nodes["Start run"]["parameters"]["options"]["response"]["response"] == {
        "neverError": True, "responseFormat": "json", "fullResponse": True}  # fmt: skip
    assert _next("End: failed") == ["Stop: failed"]  # Jay is told first, then n8n goes red
    assert nodes["Stop: failed"]["type"] == "n8n-nodes-base.stopAndError"
    assert _next("End: succeeded") == []


def test_the_connector_takes_only_what_the_contract_does() -> None:
    swagger = json.loads(CONNECTOR.read_text(encoding="utf-8"))
    assert swagger["swagger"] == "2.0"
    assert swagger["securityDefinitions"]["report_key"] == {
        "type": "apiKey", "in": "header", "name": "Authorization"}  # fmt: skip
    assert set(swagger["paths"]) == {START, END}
    for path, item in swagger["paths"].items():
        parameters = item["post"]["parameters"]
        [body] = [p["schema"] for p in parameters if p["in"] == "body"]
        theirs = _schema(path)
        assert set(body["required"]) >= set(theirs["required"])
        assert set(body["properties"]) <= set(theirs["properties"])
        if path == START:
            assert body["properties"].keys() == {"run_id", "started_at"}
        else:
            assert body["properties"]["outcome"]["enum"] == ["succeeded", "failed", "stopped"]
    assert "jrp_" not in CONNECTOR.read_text(encoding="utf-8")


def test_the_flow_is_described_with_a_stop_and_a_run_id_of_its_own() -> None:
    text = FLOW.read_text(encoding="utf-8")
    assert "pa-@{workflow()['run']['name']}" in text
    assert "body('Start_run')?['stopped']" in text
    assert re.search(r"outcome.{0,20}`stopped`.*?Terminate", text, re.S)


def _run(command: list[str], url: str, folder: Path) -> "subprocess.CompletedProcess[str]":
    env = {**os.environ, "JAY_BASE_URL": url, "JAY_REPORT_KEY": KEY}
    for name in ("http_proxy", "HTTP_PROXY"):
        env.pop(name, None)
    return subprocess.run(command, env=env, cwd=folder, capture_output=True, text=True, timeout=60)


def _stop(call: Call) -> Reply:
    if call.kind == "start":
        return Reply(body={"run_id": call.run_id, "stopped": True})
    return good(call)


def _down(call: Call) -> Reply:
    return Reply(503, {"code": "unavailable", "message": "no"})


SCRIPTS = [("sh", "sh", ["sh"]), ("powershell", "ps1", ["pwsh", "-NoProfile", "-File"])]


@pytest.mark.parametrize(("language", "suffix", "command"), SCRIPTS, ids=["curl", "pwsh"])
def test_the_script_of_the_http_page_runs(
    language: str, suffix: str, command: list[str], stub: Stub, tmp_path: Path
) -> None:
    if not shutil.which(command[0]) or (language == "sh" and sys.platform == "win32"):
        pytest.skip(f"no {command[0]} here")
    [source] = _blocks(language)
    script = tmp_path / f"report.{suffix}"
    script.write_text(source, encoding="utf-8")
    run = [*command, str(script)]

    def told(reply: Any, url: str = stub.url) -> "tuple[list[Call], str]":
        stub.calls.clear()
        stub.reply = reply
        done = _run(run, url, tmp_path)
        assert done.returncode == 0, done.stderr
        assert KEY not in done.stdout + done.stderr
        return list(stub.calls), done.stdout

    calls, out = told(good)
    assert [c.kind for c in calls] == ["start", "end"]
    assert calls[1].body["outcome"] == "succeeded"
    assert "working" in out
    assert all(c.headers["user-agent"].startswith("night-invoices/") for c in calls)
    first = calls[0].run_id
    assert told(good)[0][0].run_id != first

    calls, out = told(_stop)
    assert [c.body.get("outcome") for c in calls] == [None, "stopped"]
    assert "working" not in out

    assert "working" in told(_down)[1]
    assert "working" in told(good, "http://127.0.0.1:1")[1]

    began = time.monotonic()
    assert "working" in told(lambda call: Reply(silent=True))[1]
    assert time.monotonic() - began < 30  # two calls of 5 seconds each, and no more

    began = time.monotonic()
    assert "working" in told(lambda call: Reply(body=b"{", more=1))[1]  # stalls after its headers
    assert time.monotonic() - began < 30

    def stop_in_a_503(call: Call) -> Reply:
        return Reply(503, {"run_id": call.run_id, "stopped": True})

    assert "working" in told(stop_in_a_503)[1]
    calls, out = told(good, stub.url.replace("//", "//localhost:1@"))
    assert calls == [] and "working" in out

    # what many scripts have at the top: it must change nothing of the above
    strict = "set -e\nset -u\n" if language == "sh" else "Set-StrictMode -Version Latest\n"
    failing = source.replace('echo "working"', "false").replace(
        'Write-Output "working"', "throw 'no'")  # fmt: skip
    for text in (failing, strict + failing):
        script.write_text(text, encoding="utf-8")
        stub.calls.clear()
        stub.reply = good
        assert _run(run, stub.url, tmp_path).returncode != 0
        assert stub.calls[-1].body["outcome"] == "failed"
    script.write_text(strict + source, encoding="utf-8")
    assert [c.body["outcome"] for c in told(good)[0][1:]] == ["succeeded"]
    assert "working" in told(good, "http://127.0.0.1:1")[1]


@pytest.mark.skipif(
    not shutil.which("curl") or sys.platform == "win32", reason="no curl and sh here"
)
def test_the_curl_script_keeps_a_plain_call_from_a_proxy(
    stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [source] = _blocks("sh")
    script = tmp_path / "report.sh"
    script.write_text(source, encoding="utf-8")
    proxy = Stub()
    try:
        monkeypatch.setenv("all_proxy", proxy.url)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        assert _run(["sh", str(script)], stub.url, tmp_path).returncode == 0
        assert proxy.calls == [] and [c.kind for c in stub.calls] == ["start", "end"]
    finally:
        proxy.close()


@pytest.mark.parametrize(
    "heading", ["Going on with it", "Say something to a task at work", "The report as a file"]
)
def test_the_agents_pages_further_examples_run(
    heading: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # as with Jay: a task has not moved when `run` or `answer` returns, only when it is looked at
    monkeypatch.setattr(FakeJay, "_later", True)
    page = (ROOT / "docs" / "agents.md").read_text(encoding="utf-8")
    [section] = re.findall(rf"^## {heading}\n(.*?)(?=^## )", page, re.M | re.S)
    [source] = re.findall(r"^```python\n(.*?)^```$", section, re.M | re.S)
    program: dict[str, Any] = {"__name__": "agents_page"}
    exec(compile(source, "agents.md", "exec"), program)
    if heading == "The report as a file":
        assert list(program["folder"].iterdir())
