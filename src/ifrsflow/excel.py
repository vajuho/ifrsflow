from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import duckdb
from xlsxwriter.utility import xl_col_to_name

from ifrsflow.assumptions import DEFAULTS, Assumption
from ifrsflow.company_data import load_company
from ifrsflow.models import Company
from ifrsflow.pricefile import load_prices
from ifrsflow.sheets.dcf import write_dcf
from ifrsflow.sheets.gaps import name_blank_rows
from ifrsflow.sheets.market import write_market_data
from ifrsflow.sheets.ratio_sheets import write_ratios, write_valuation
from ifrsflow.sheets.reference import write_definitions, write_sources
from ifrsflow.sheets.statements import (
    statement_rows,
    write_statements,
    write_twelve_months,
)
from ifrsflow.sheets.summary import write_summary
from ifrsflow.workbook import (
    BALANCE,
    CASHFLOW,
    INCOME,
    RATIOS,
    SUMMARY,
    VALUATION,
    Book,
)

log = logging.getLogger(__name__)


# `missing`, if given, gets {column: missing inputs} for the Valuation columns with gaps
def export_company(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                   years: int = 10, prices_csv: Path | None = None,
                   missing: dict | None = None,
                   assumptions: dict[str, Assumption] | None = None,
                   today: date | None = None) -> Path:
    today, assumptions = today or date.today(), assumptions or DEFAULTS
    data = load_company(con, company.company_id, years)
    if not data.years:
        raise LookupError(f"No stored figures for {company.name}")
    prices = load_prices(prices_csv)
    unused = sorted({key for key, row in prices.items() if row.get("price") is not None}
                    - {str(fy) for fy in data.years} - {"latest"})
    if unused:
        log.warning("price file rows for %s ignored: the export covers %s-%s",
                    ", ".join(unused), data.years[0], data.years[-1])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    book = Book(path, twelve_months=bool(data.ltm), dcf=not data.financial)
    book.year_cols = [xl_col_to_name(2 + j) for j in range(len(data.periods))]
    book.newest_col = book.year_cols[data.periods.index(data.newest)]
    book.latest_col = xl_col_to_name(2 + len(data.years))

    # Formulas refer to other sheets by row number, so the rows are numbered before any is written
    statements = statement_rows(data)
    for sheet, rows in statements.items():
        book.rows[sheet].update({row[0]: r for r, row in enumerate(rows, start=5)})
    if data.ltm:
        write_twelve_months(book, data, statements)
    write_market_data(book, data, prices)
    write_statements(book, data, statements)
    ratios = write_ratios(book, data)
    valuation, latest = write_valuation(book, data, prices)
    if not data.financial:
        write_dcf(book, data, assumptions, latest)
    write_definitions(book, data, [*ratios, *valuation])
    write_sources(book, company, data)
    write_summary(book, company, data, latest, assumptions, today, prices_csv)
    for sheet in (INCOME, BALANCE, CASHFLOW, RATIOS):
        name_blank_rows(book, sheet, data)
    book.ws[SUMMARY].activate()

    if missing is not None:
        for c, column in enumerate([*map(str, data.years), "latest"], start=3):
            text = book.value(VALUATION, book.rows[VALUATION]["missing_inputs"], c)
            if isinstance(text, str) and text:
                missing[column] = text
    errors = book.close()
    if errors:
        raise RuntimeError(f"formula errors in the workbook: {errors[:5]}")
    return path
