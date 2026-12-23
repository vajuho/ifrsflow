"""The prices file (CSV): reading, and writing the template to fill in."""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import duckdb

from ifrsflow.company_data import load_company
from ifrsflow.models import Company


class PriceFileError(ValueError):
    """The --prices CSV cannot be read."""


def load_prices(path: Path | None) -> dict[str, dict]:
    """CSV columns: fiscal_year (a year or 'latest'), price, currency, source,
    retrieved (YYYY-MM-DD), and optionally fx_rate (price currency -> statement
    currency) and split_since_report (on the 'latest' row, e.g. 10 for 10:1).
    Semicolon-separated files may use a decimal comma."""
    if not path:
        return {}
    text = Path(path).read_text(encoding="utf-8-sig")
    if text.lower().startswith("sep="):  # Excel's separator hint, as in the template
        text = text.split("\n", 1)[1] if "\n" in text else ""
    header = next(iter(text.splitlines()), "")
    delimiter = ";" if header.count(";") > header.count(",") else ","

    def number(row, key, line):
        raw = (row.get(key) or "").strip().replace(" ", "")
        if not raw:
            return None
        if delimiter == ";":
            raw = raw.replace(",", ".")
        try:
            return float(raw)
        except ValueError:
            raise PriceFileError(f"{path}, line {line}: {key} {raw!r} is not a number "
                                 "(write 1234.56)") from None

    out = {}
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    missing = {"fiscal_year", "price"} - set(reader.fieldnames or [])
    if missing:
        raise PriceFileError(f"{path}: missing column(s) {', '.join(sorted(missing))}; "
                             "expected fiscal_year,price,currency,source,retrieved")
    for line, row in enumerate(reader, start=2):
        key = (row.get("fiscal_year") or "").strip().lower()
        if key != "latest" and not key.isdigit():
            raise PriceFileError(f"{path}, line {line}: fiscal_year must be a year or "
                                 f"'latest', not {key!r}")
        retrieved = (row.get("retrieved") or "").strip()
        try:
            retrieved_date = date.fromisoformat(retrieved) if retrieved else None
        except ValueError:
            raise PriceFileError(f"{path}, line {line}: retrieved {retrieved!r} must be "
                                 "YYYY-MM-DD") from None
        out[key] = {
            "price": number(row, "price", line),
            "currency": (row.get("currency") or "").strip().upper(),
            "source": (row.get("source") or "").strip(),
            "retrieved": retrieved_date,
            "fx_rate": number(row, "fx_rate", line),
            "split": number(row, "split_since_report", line),
        }
    return out


PRICE_COLUMNS = ["fiscal_year", "fiscal_year_end", "price", "currency", "source", "retrieved",
                 "fx_rate", "split_since_report"]


def write_price_template(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                         years: int = 10) -> Path:
    """A prices file to fill in: one row per fiscal year with its year-end date (the
    day whose closing price is wanted), and a 'latest' row. Not overwritten."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} already exists")
    data = load_company(con, company.company_id, years)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write("sep=,\r\n")  # so that Excel splits the columns in any locale
        w = csv.writer(fh)
        w.writerow(PRICE_COLUMNS)
        for fy in data.years:
            w.writerow([fy, data.year_end[fy].isoformat(), "", data.currency, "", "", "", ""])
        w.writerow(["latest", "", "", data.currency, "", "", "", ""])
    return path
