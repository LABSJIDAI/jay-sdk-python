import pytest
from tools import line_status

from jay_sdk import ToolError
from jay_sdk.testing import FakeJay


def test_a_line_answers() -> None:
    assert FakeJay().call(line_status, line="L2") == {
        "line": "L2",
        "running": False,
        "open_orders": 5,
    }


def test_an_unknown_line_says_which_there_are() -> None:
    with pytest.raises(ToolError, match="L1, L2"):
        FakeJay().call(line_status, line="L9")
