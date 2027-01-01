from __future__ import annotations

import csv
import io
import math
import re
from datetime import date
from pathlib import Path

import duckdb

from ifrsflow.company_data import load_company
from ifrsflow.files import read_csv_lines, write_file
from ifrsflow.models import Company

PRICE_COLUMNS = ["fiscal_year", "fiscal_year_end", "price", "currency", "source", "retrieved",
                 "fx_rate", "split_since_report", "shares_per_adr"]
# Some exchanges quote in hundredths of the currency: London in pence
MINOR_UNITS = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ZAC": "ZAR", "ILA": "ILS"}
_FINNISH_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")


class PriceFileError(ValueError):
    pass


# GBX or GBp -> (GBP, 100): the currency, and what to divide the price by
def major_currency(code: str) -> tuple[str, int]:
    code = code.strip()
    unit = code if code in MINOR_UNITS else code.upper()
    return (MINOR_UNITS[unit], 100) if unit in MINOR_UNITS else (unit, 1)


# 1234.56, and in a semicolon file also 1 234,56 and 1.234,56
def parse_number(text: str, delimiter: str = ",") -> float | None:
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
    if found := _FINNISH_DATE.fullmatch(text):
        day, month, year = map(int, found.groups())
        return date(year, month, day)
    return date.fromisoformat(text)


# The rows as text, after checking them, and the delimiter of the file
def read_price_rows(path: Path) -> tuple[list[dict[str, str]], str]:
    lines, delimiter, first = read_csv_lines(path)
    header = next(csv.reader(lines[:1], delimiter=delimiter), [])
    # text the user wrote in a column without a heading must survive too
    names = [name.strip() or f"column {i}" for i, name in enumerate(header, start=1)]
    width = max((len(row) for row in csv.reader(lines[1:], delimiter=delimiter)), default=0)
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
        if key != "latest" and not key.isdecimal():
            raise PriceFileError(f"{where}: fiscal_year must be a year or 'latest', not {key!r}")
        if key in seen:
            raise PriceFileError(f"{where}: {key} is in the file twice")
        seen.add(key)
        _check_values(row, delimiter, where)
        rows.append(row)
    return rows, delimiter


def _check_values(row: dict[str, str], delimiter: str, where: str) -> None:
    if delimiter == "," and row.get("currency", "").isdigit():
        raise PriceFileError(f"{where}: the currency is {row['currency']!r}. Does the price "
                             "have a decimal comma? Write 94.70, not 94,70")
    for column in ("price", "fx_rate", "split_since_report", "shares_per_adr"):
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


# {fiscal year or "latest": {price, currency, ...}}, with pence converted to pounds
def load_prices(path: Path | None) -> dict[str, dict]:
    if not path:
        return {}
    rows, delimiter = read_price_rows(path)
    prices = {}
    for row in rows:
        price = parse_number(row["price"], delimiter)
        currency, divisor = major_currency(row.get("currency", ""))
        prices[row["fiscal_year"]] = {
            "price": price if price is None else price / divisor,
            "currency": currency,
            "source": row.get("source", ""),
            "retrieved": parse_date(row.get("retrieved", "")),
            "fx_rate": parse_number(row.get("fx_rate", ""), delimiter),
            "split": parse_number(row.get("split_since_report", ""), delimiter),
            "shares_per_adr": parse_number(row.get("shares_per_adr", ""), delimiter),
        }
    return prices


# Columns the user has added are kept
def write_price_rows(path: Path, rows: list[dict], delimiter: str = ",") -> None:
    extra = dict.fromkeys(k for row in rows for k, v in row.items()
                          if k not in PRICE_COLUMNS and (v or not k.startswith("column ")))
    text = io.StringIO()
    text.write(f"sep={delimiter}\r\n")  # so that Excel splits the columns in any locale
    writer = csv.DictWriter(text, fieldnames=[*PRICE_COLUMNS, *extra], delimiter=delimiter,
                            restval="", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    write_file(path, text.getvalue().encode("utf-8"))


def write_price_template(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                         years: int = 10) -> Path:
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
