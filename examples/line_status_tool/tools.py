"""One tool: the state of a production line. The lines here are made up; read your own system."""

from dataclasses import dataclass

from jay_sdk import Jay, ToolError, tool

LINES = {"L1": (True, 2), "L2": (False, 5)}  # running, open orders


@dataclass
class LineStatus:
    line: str
    running: bool
    open_orders: int


@tool(effect="read", returns=(), title="Line status")
def line_status(line: str) -> LineStatus:
    """Current state of a production line, L1 or L2: whether it runs and its open orders."""
    if line not in LINES:
        raise ToolError(f"No such line; the lines are {', '.join(LINES)}")
    running, open_orders = LINES[line]
    return LineStatus(line, running, open_orders)


if __name__ == "__main__":
    Jay().serve(tools=[line_status])
