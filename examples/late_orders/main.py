"""Write the orders of a day that are late to a file, as a run Jay is told of."""

from __future__ import annotations

import csv
import sys
from datetime import date, timedelta
from pathlib import Path

from jay_sdk import Jay, Stopped

PROGRAM = "sales__late-orders"  # yours, as the report key was made for
QUERY = "late_orders"  # one of your own queries, with a date parameter `day`


def run(jay: Jay, out: Path, day: date) -> None:
    with jay.track(PROGRAM) as tracked:  # raises Stopped, and nothing below runs
        result = jay.query(QUERY, day=day)
        if result.sample:  # never over a real file
            raise SystemExit(f"Jay gave made-up rows here, so {out} is not written.")
        orders = result.rows()  # raises NotWhole before the file is touched
        with out.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, [column["name"] for column in result.columns])
            writer.writeheader()
            writer.writerows(orders)
        tracked.note(f"{len(orders)} late orders")  # a count, no customer data


def main() -> None:
    try:
        run(Jay(), Path("late.csv"), date.today() - timedelta(days=1))
    except Stopped:
        print("Jay asks this program to stop; nothing done.", file=sys.stderr)


if __name__ == "__main__":
    main()
