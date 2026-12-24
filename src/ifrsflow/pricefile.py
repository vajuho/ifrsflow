"""The prices file (CSV): reading it, writing it, and the template to fill in.

People edit this file in Excel, so what Excel saves must be readable: a semicolon file
with decimal commas, dates such as 31.12.2024 and Windows encoding in a Finnish locale.
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import date
from pathlib import Path

import duckdb

from ifrsflow.company_data import load_company
from ifrsflow.files import read_text, write_file
from ifrsflow.models import Company

PRICE_COLUMNS = ["fiscal_year", "fiscal_year_end", "price", "currency", "source", "retrieved",
                 "fx_rate", "split_since_report"]
# Some exchanges quote in hundredths of the currency: London in pence
MINOR_UNITS = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ZAC": "ZAR", "ILA": "ILS"}
_FINNISH_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")


class PriceFileError(ValueError):
    """The prices file cannot be read."""


def major_currency(code: str) -> tuple[str, int]:
    """('GBX' or 'GBp') -> ('GBP', 100): the currency, and what to divide the price by."""
    code = code.strip()
    unit = code if code in MINOR_UNITS else code.upper()
    return (MINOR_UNITS[unit], 100) if unit in MINOR_UNITS else (unit, 1)


def parse_number(text: str, delimiter: str = ",") -> float | None:
    """'1234.56', or in a semicolon file also '1 234,56' and '1.234,56'."""
    raw = re.sub(r"\s", "", text)  # \s covers the non-breaking spaces Excel writes
    if not raw:
        return None
    if delimiter == ";" and "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    value = float(raw)
    if not math.isfinite(value):  # float() accepts "nan" and "inf"
        raise ValueError(raw)
    return value


def parse_date(text: str) -> date | None:
    text = text.strip()
    if not text:
        return None
    if m := _FINNISH_DATE.fullmatch(text):
        return date(int(m[3]), int(m[2]), int(m[1]))
    return date.fromisoformat(text)


def read_price_rows(path: Path) -> tuple[list[dict[str, str]], str]:
    """The file's rows as text, checked, and the delimiter it uses."""
    lines = read_text(path).splitlines()
    first = 1
    if lines and lines[0].lower().startswith("sep="):  # tells Excel the separator
        lines, first = lines[1:], 2
    header = lines[0] if lines else ""
    delimiter = ";" if header.count(";") > header.count(",") else ","
    # text the user wrote in a column without a heading must survive too
    names = [name.strip() or f"column {i}"
             for i, name in enumerate(next(csv.reader([header], delimiter=delimiter), []), 1)]
    width = max((len(r) for r in csv.reader(lines[1:], delimiter=delimiter)), default=0)
    names += [f"column {i}" for i in range(len(names) + 1, width + 1)]
    reader = csv.DictReader(lines[1:], fieldnames=names, delimiter=delimiter)
    missing = {"fiscal_year", "price"} - set(names)
    if missing:
        raise PriceFileError(f"{path}: missing column(s) {', '.join(sorted(missing))}; "
                             "expected fiscal_year,price,currency,source,retrieved")
    rows, seen = [], set()
    for record in reader:
        row = {(k or "").strip(): (v or "").strip() for k, v in record.items()}
        if not any(row.values()):
            continue
        where = f"{path}, line {first + reader.line_num}"
        key = row["fiscal_year"] = row["fiscal_year"].lower()
        if key != "latest" and not key.isdigit():
            raise PriceFileError(f"{where}: fiscal_year must be a year or 'latest', not {key!r}")
        if key in seen:
            raise PriceFileError(f"{where}: {key} is in the file twice")
        seen.add(key)
        for column in ("price", "fx_rate", "split_since_report"):
            value = row.get(column, "")
            try:
                number = parse_number(value, delimiter)
            except ValueError:
                raise PriceFileError(f"{where}: {column} {value!r} is not a number "
                                     "(write 1234.56)") from None
            if number is not None and number <= 0:
                raise PriceFileError(f"{where}: {column} must be above zero, not {value!r}; "
                                     "leave it empty if it is not known")
        try:
            parse_date(row.get("retrieved", ""))
        except ValueError:
            raise PriceFileError(f"{where}: retrieved {row['retrieved']!r} must be "
                                 "YYYY-MM-DD") from None
        rows.append(row)
    return rows, delimiter


def load_prices(path: Path | None) -> dict[str, dict]:
    """{fiscal year or 'latest': price, currency, source, retrieved, fx_rate, split}.
    Prices in pence are converted to pounds."""
    if not path:
        return {}
    rows, delimiter = read_price_rows(path)
    out = {}
    for row in rows:
        price = parse_number(row["price"], delimiter)
        currency, divisor = major_currency(row.get("currency", ""))
        out[row["fiscal_year"]] = {
            "price": price if price is None else price / divisor,
            "currency": currency,
            "source": row.get("source", ""),
            "retrieved": parse_date(row.get("retrieved", "")),
            "fx_rate": parse_number(row.get("fx_rate", ""), delimiter),
            "split": parse_number(row.get("split_since_report", ""), delimiter),
        }
    return out


def write_price_rows(path: Path, rows: list[dict], delimiter: str = ",") -> None:
    """Write the file, with any columns the user added."""
    extra = dict.fromkeys(k for row in rows for k, v in row.items()
                          if k not in PRICE_COLUMNS and (v or not k.startswith("column ")))
    buf = io.StringIO()
    buf.write(f"sep={delimiter}\r\n")  # so that Excel splits the columns in any locale
    writer = csv.DictWriter(buf, fieldnames=[*PRICE_COLUMNS, *extra], delimiter=delimiter,
                            restval="", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    write_file(path, buf.getvalue().encode("utf-8"))


def write_price_template(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                         years: int = 10) -> Path:
    """A prices file to fill in: one row per fiscal year with its year-end date (the
    day whose closing price is wanted), and a 'latest' row. Never overwrites a file."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} already exists")
    data = load_company(con, company.company_id, years)
    if not data.years:
        raise LookupError(f"No stored figures for {company.name}")
    rows = [{"fiscal_year": str(fy), "fiscal_year_end": data.year_end[fy].isoformat(),
             "currency": data.currency} for fy in data.years]
    write_price_rows(path, [*rows, {"fiscal_year": "latest", "currency": data.currency}])
    return path
