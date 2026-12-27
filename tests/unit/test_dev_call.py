"""`jay dev FILE` and `jay call NAME 'JSON'`."""

import io
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cli import start, until
from issuer import Issuer
from paired import pair
from server import Reply, Stub, refusal
from serving import Serving

from jay_sdk import _dev
from jay_sdk._cli import main

_FILE = """
from jay_sdk import Jay, tool

@tool(effect="read", returns=())
def ping() -> str:
    "{words}"
    return "pong"

Jay().serve(tools=[ping])
"""


@pytest.fixture
def jay_side(stub: Stub, issuer: Issuer, monkeypatch: pytest.MonkeyPatch) -> Serving:
    monkeypatch.setenv("JAY_BASE_URL", stub.url)
    roof = Serving(stub, issuer)
    pair(roof)
    return roof


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_dev_starts_again_when_a_file_changes_and_waits_when_it_does_not_parse(
    jay_side: Serving, tmp_path: Path
) -> None:
    folder = tmp_path / "program"
    folder.mkdir()
    program = folder / "tools.py"
    program.write_text(_FILE.format(words="Answers."))
    (folder / "broken_and_untouched.py").write_text("def (")

    def words() -> list[str]:
        return [tools[0]["description"] for tools in jay_side.declared]

    fast = "import jay_sdk._dev as d\nd.WATCH_EVERY = 0.05\n"
    process = start("dev", str(program), before=fast)
    assert process.stderr is not None
    try:
        until(lambda: words() == ["Answers."])
        jay_side.answer = _answer()
        assert main(["call", "ping", "{}"]) == 0  # beside `jay dev`, as a copy of its own
        program.write_text(_FILE.format(words="Answers again."))
        until(lambda: words() == ["Answers.", "Answers again."])
        program.write_text("def (")
        heard = ""
        while "does not parse" not in heard:
            line = process.stderr.readline()
            assert line, heard
            heard += line
        assert len(words()) == 2 and "tools.py:1" in heard
        program.write_text(_FILE.format(words="Mended."))
        until(lambda: words()[2:] == ["Mended."])
        process.send_signal(signal.SIGINT)
        process.communicate(timeout=20)
    finally:
        process.kill()
    assert process.returncode == 130
    copies = {call.body["copy"] for call in jay_side.stub.of("POST /sdk/v1/token")}
    assert len(copies) == 2  # every start of `dev` is one, `call` another
    assert len(jay_side.left) == 4


def _answer(**more: object) -> dict[str, object]:
    said = {"digest": "a" * 64, "outcome": "done", "result": {"state": "café\x9b"},
            "error": None, "milliseconds": 12}  # fmt: skip
    return {**said, **more}


def test_call_shows_what_the_tool_gave(
    jay_side: Serving, capsys: pytest.CaptureFixture[str]
) -> None:
    jay_side.answer = _answer()
    assert main(["call", "line_status", '{"line": "3"}']) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == {"state": "café\x9b"} and "\x9b" not in out and "é" in out
    assert "12 ms" in err
    assert jay_side.tried == [("line_status", {"line": "3"})]
    assert len(jay_side.left) == 1


def test_call_reads_the_values_from_standard_input_with_a_dash(
    jay_side: Serving, monkeypatch: pytest.MonkeyPatch
) -> None:
    jay_side.answer = _answer()
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"line": "4"}\n'))
    assert main(["call", "line_status", "-", "--project", "billing"]) == 0
    assert jay_side.tried == [("line_status", {"line": "4"})]
    [asked] = jay_side.stub.of("POST /sdk/v1/tools/{name}/try")
    assert asked.headers["jay-project"] == "billing"


def test_call_that_did_not_end_well(jay_side: Serving, capsys: pytest.CaptureFixture[str]) -> None:
    jay_side.answer = _answer(outcome="failed", result=None, error="No such line\x1b[2J")
    assert main(["call", "line_status", '{"line": "3"}']) == 1
    out, err = capsys.readouterr()
    assert out == "" and "failed: No such line?[2J" in err


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (refusal(409, "not_served"), "jay dev"),
        (Reply(422, {"code": "arguments_refused", "message": "no", "field": "line"}), "(line)"),
    ],
)
def test_call_that_jay_refuses(
    jay_side: Serving, capsys: pytest.CaptureFixture[str], reply: Reply, said: str
) -> None:
    jay_side.instead["try"] = [reply]
    assert main(["call", "line_status", "{}"]) == 1
    assert said in capsys.readouterr().err


@pytest.mark.parametrize("given", ["SECRET", "[1]", '{"a": NaN}'])
def test_call_takes_a_json_object_and_repeats_nothing(
    jay_side: Serving, capsys: pytest.CaptureFixture[str], given: str
) -> None:
    assert main(["call", "line_status", given]) == 2
    err = capsys.readouterr().err
    assert "JSON object" in err and "SECRET" not in err and jay_side.stub.calls == []


def test_call_takes_a_result_at_the_limit(
    jay_side: Serving, capsys: pytest.CaptureFixture[str]
) -> None:
    jay_side.answer = _answer(result="x" * 65534)  # 64 KB with its quotes
    assert main(["call", "line_status", "{}"]) == 0
    assert len(capsys.readouterr().out) > 65534


def test_call_says_a_tools_words_whole(
    jay_side: Serving, capsys: pytest.CaptureFixture[str]
) -> None:
    jay_side.answer = _answer(outcome="failed", result=None, error="w" * 499 + "!")
    assert main(["call", "line_status", "{}"]) == 1
    assert "w" * 499 + "!" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_dev_says_that_it_waits_for_the_version_before(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_dev, "STOP_SAY", 0.1)
    code = (
        "import signal, sys, time\n"
        "def later(*_):\n    time.sleep(0.5)\n    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, later)\nprint(flush=True)\ntime.sleep(30)\n"
    )
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE) as child:
        assert child.stdout is not None
        child.stdout.readline()
        _dev._stop(child)
    assert capsys.readouterr().err.count("waiting for") == 1 and child.returncode is not None


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_a_dev_that_was_killed_leaves_no_child_behind(jay_side: Serving, tmp_path: Path) -> None:
    program = tmp_path / "tools.py"
    program.write_text(_FILE.format(words="Answers."))
    process = start("dev", str(program))
    try:
        until(lambda: jay_side.declared)
    finally:
        process.kill()
        process.wait(10)
    # its pipe ends when the child, which holds it too, is gone
    process.communicate(timeout=20)
    assert len(jay_side.left) == 1  # it finished and gave its place back


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_dev_starts_again_when_the_instructions_change(jay_side: Serving, tmp_path: Path) -> None:
    folder = tmp_path / "program"
    (folder / "elsewhere").mkdir(parents=True)
    how = folder / "elsewhere" / "how.md"
    how.write_text("Plan.", encoding="utf-8")
    program = folder / "agent.py"
    program.write_text(_AGENT)
    fast = "import jay_sdk._dev as d\nd.WATCH_EVERY = 0.05\n"
    process = start("dev", str(program), before=fast)

    def words() -> list[str]:
        return [agents[0]["instructions"] for agents in jay_side.declared_agents]

    try:
        until(lambda: words() == ["Plan."])
        time.sleep(0.3)  # reading the file is no change of it
        assert words() == ["Plan."]
        how.write_text("Plan better.", encoding="utf-8")
        until(lambda: words() == ["Plan.", "Plan better."])
        process.send_signal(signal.SIGINT)
        process.communicate(timeout=20)
    finally:
        process.kill()


_AGENT = """
from dataclasses import dataclass
from pathlib import Path

from jay_sdk import Agent, Jay


@dataclass
class Plan:
    total: int


planner = Agent(
    "planner", description="Plans.", instructions=Path("elsewhere/how.md"), output=Plan
)
Jay().serve(agents=[planner])
"""


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
def test_dev_says_of_a_file_that_runs_nothing_and_its_lines_come_at_once(
    jay_side: Serving, tmp_path: Path
) -> None:
    program = tmp_path / "idle.py"
    program.write_text("print('the program spoke')\nimport time\ntime.sleep(2)\n")
    fast = "import jay_sdk._dev as d\nd.WATCH_EVERY = 0.05\n"
    process = start("dev", str(program), before=fast)
    assert process.stdout is not None and process.stderr is not None
    try:
        began = time.monotonic()
        assert process.stdout.readline() == "the program spoke\n"
        assert time.monotonic() - began < 1.5  # not when the program ends
        heard = ""
        while "waiting for a change" not in heard:
            heard += process.stderr.readline()
        assert "without calling jay.serve or running an agent" in heard
    finally:
        process.send_signal(signal.SIGINT)
        process.communicate(timeout=20)


_GOT = """
import jay_sdk._query
from jay_sdk import Jay

jay_sdk._query.RETRY_FOR = 0  # the stub has no such task: asked once

try:
    Jay().agents.get("a-task")
except Exception:
    pass  # no such task
"""
_SERVED = """
import threading

from jay_sdk import Jay, tool

@tool(effect="read", returns=())
def ping() -> str:
    "Answers."
    return "pong"

jay = Jay()
threading.Timer(1, jay.stop).start()
jay.serve(tools=[ping])
"""


@pytest.mark.skipif(sys.platform == "win32", reason="signals of another kind")
@pytest.mark.parametrize("source", [_GOT, _SERVED])
def test_dev_says_nothing_of_a_program_that_used_jay(
    jay_side: Serving, tmp_path: Path, source: str
) -> None:
    program = tmp_path / "used.py"
    program.write_text(source)
    fast = "import jay_sdk._dev as d\nd.WATCH_EVERY = 0.05\n"
    process = start("dev", str(program), before=fast)
    assert process.stderr is not None
    heard = ""
    try:
        while "waiting for a change" not in heard:
            line = process.stderr.readline()
            assert line, heard
            heard += line
        assert "used.py ended (0); waiting" in heard
    finally:
        process.send_signal(signal.SIGINT)
        process.communicate(timeout=20)
