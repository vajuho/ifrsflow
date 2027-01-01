from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ifrsflow.files import read_csv_lines, write_file
from ifrsflow.pricefile import parse_number

ASSUMPTIONS_FILE = Path("assumptions.csv")
COLUMNS = ["assumption", "value_percent", "source"]


class AssumptionFileError(ValueError):
    pass


@dataclass
class Assumption:
    percent: float
    source: str

    # The date in the source text, such as 2026-12-29
    @property
    def as_of(self) -> date | None:
        found = re.search(r"\d{4}-\d{2}-\d{2}", self.source)
        try:
            return date.fromisoformat(found[0]) if found else None
        except ValueError:
            return None


DEFAULTS = {
    "bond_yield": Assumption(6.15, "Moody's Aaa corporate bond yield 2026-12-29, FRED series DAAA"),
    "growth_cap": Assumption(15, "Own choice: highest yearly growth used"),
    "discount_rate": Assumption(9, "Own choice: yearly return wanted"),
    "long_term_growth": Assumption(2.5, "Own choice: yearly growth after year 10"),
}
# Lowest and highest value accepted: 0.09 written for 9 per cent is caught
LIMITS = {"bond_yield": (0.5, 30), "growth_cap": (0, 100), "discount_rate": (1, 50),
          "long_term_growth": (-5, 10)}


def write_assumptions(path: Path) -> None:
    text = io.StringIO()
    text.write("sep=,\r\n")  # so that Excel splits the columns in any locale
    writer = csv.writer(text)
    writer.writerow(COLUMNS)
    writer.writerows([key, f"{a.percent:g}", a.source] for key, a in DEFAULTS.items())
    write_file(path, text.getvalue().encode("utf-8"))


# A value that is left out or empty keeps its default
def load_assumptions(path: Path) -> dict[str, Assumption]:
    lines, delimiter, _ = read_csv_lines(path)
    reader = csv.DictReader(lines, delimiter=delimiter)
    missing = {"assumption", "value_percent"} - set(reader.fieldnames or [])
    if missing:
        raise AssumptionFileError(f"{path}: missing column(s) {', '.join(sorted(missing))}")
    assumptions = dict(DEFAULTS)
    for row in reader:
        key = (row["assumption"] or "").strip().lower()
        text = (row["value_percent"] or "").strip()
        if not key or not text:
            continue
        if key not in DEFAULTS:
            raise AssumptionFileError(f"{path}: unknown assumption {key!r}; the names are "
                                      f"{', '.join(DEFAULTS)}")
        try:
            percent = parse_number(text.rstrip("%"), delimiter)
        except ValueError:
            percent = None
        if percent is None:
            raise AssumptionFileError(f"{path}: {key} {text!r} is not a number (write 6.12)")
        low, high = LIMITS[key]
        if not low <= percent <= high:
            raise AssumptionFileError(f"{path}: {key} is {text}, but must be between {low} and "
                                      f"{high}. It is in per cent: write 9 for 9%")
        assumptions[key] = Assumption(percent, (row.get("source") or "").strip())
    if assumptions["discount_rate"].percent <= assumptions["long_term_growth"].percent:
        raise AssumptionFileError(f"{path}: discount_rate must be above long_term_growth")
    return assumptions
