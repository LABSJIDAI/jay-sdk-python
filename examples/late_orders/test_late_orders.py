from datetime import date
from pathlib import Path

import pytest
from main import PROGRAM, QUERY, run

from jay_sdk import NotWhole, Stopped
from jay_sdk.testing import FakeJay

DAY = date(2026, 3, 20)
ORDER = {"order_no": "EX-0002", "due_date": "2026-03-20"}


def test_the_late_orders_of_the_day_are_written(tmp_path: Path) -> None:
    jay, out = FakeJay(answers={QUERY: [ORDER]}), tmp_path / "late.csv"
    run(jay, out, DAY)
    assert out.read_text(encoding="utf-8").splitlines() == [
        "order_no,due_date",
        "EX-0002,2026-03-20",
    ]
    assert jay.reads == [(QUERY, {"day": "2026-03-20"})]
    [seen] = jay.runs
    assert (seen.program, seen.outcome, seen.note) == (PROGRAM, "succeeded", "1 late orders")


def test_made_up_rows_do_not_replace_a_file(tmp_path: Path) -> None:
    jay = FakeJay(answers={QUERY: [ORDER]}, sample=[QUERY])
    out = tmp_path / "late.csv"
    out.write_text("real", encoding="utf-8")
    with pytest.raises(SystemExit) as ended:
        run(jay, out, DAY)
    assert "made-up" in str(ended.value.code)  # said, and the exit status is 1
    assert out.read_text(encoding="utf-8") == "real"
    assert jay.runs[0].outcome == "failed"


def test_half_an_answer_does_not_replace_a_file(tmp_path: Path) -> None:
    jay = FakeJay(answers={QUERY: [ORDER]}, part=[QUERY])
    out = tmp_path / "late.csv"
    out.write_text("real", encoding="utf-8")
    with pytest.raises(NotWhole):
        run(jay, out, DAY)
    assert out.read_text(encoding="utf-8") == "real"


def test_a_stopped_program_reads_and_writes_nothing(tmp_path: Path) -> None:
    jay, out = FakeJay(stopped=[PROGRAM]), tmp_path / "late.csv"
    with pytest.raises(Stopped):
        run(jay, out, DAY)
    assert not out.exists() and not jay.reads
