"""The workbook being built: sheet names, styles, and cells with formulas and results."""
from __future__ import annotations

import re
import shutil
import zipfile
from datetime import date
from pathlib import Path

import xlsxwriter
from xlsxwriter.utility import xl_rowcol_to_cell

from ifrsflow.xlformula import Evaluator, XLError

NAVY, ACCENT, LIGHT, BORDER = "#1F3A5F", "#2E75B6", "#EAF1F8", "#D0D7E2"
GREY, TEXT, WHITE = "#6B7280", "#1F2937", "#FFFFFF"
PALETTE = ["#1F3A5F", "#2E75B6", "#8FB8DE", "#2A9D8F", "#E9A23B"]
GRIDLINE = "#E5E7EB"
INPUT_BLUE, INPUT_FILL = "#0000FF", "#FFF2CC"

AMT = '#,##0_);(#,##0);"–"_)'
PCT = '0.0%_);[Red](0.0%);"–"_)'
MULT = '0.00"x"_);(0.00"x");"–"_)'
MULT1 = '0.0"x"_);(0.0"x");"–"_)'
PER_SHARE = "0.00"
YEAR = "0"
DATE = "yyyy-mm-dd"

SUMMARY, INCOME, BALANCE, CASHFLOW = "Summary", "Income statement", "Balance sheet", "Cash flow"
RATIOS, VALUATION, DEFINITIONS = "Ratios", "Valuation", "Ratio definitions"
MARKET, SOURCES = "Market data", "Sources"
SHEETS = [SUMMARY, INCOME, BALANCE, CASHFLOW, RATIOS, VALUATION, DEFINITIONS, MARKET, SOURCES]
STATEMENTS = (INCOME, BALANCE, CASHFLOW)
TAB_COLOURS = {SUMMARY: NAVY, INCOME: ACCENT, BALANCE: ACCENT, CASHFLOW: ACCENT,
               RATIOS: ACCENT, VALUATION: ACCENT, DEFINITIONS: "#7F8C9D",
               MARKET: "#7F8C9D", SOURCES: "#7F8C9D"}


def pt_to_px(pt: float) -> int:
    return round(pt * 4 / 3)


class Text(str):
    """Text typed by the user: never a formula, even if it starts with "="."""


def _is_formula(value) -> bool:
    return isinstance(value, str) and value.startswith("=") and not isinstance(value, Text)


class Book:
    """Collects cells (value or formula, plus style) and writes them on close,
    after computing every formula's result."""

    def __init__(self, path: Path) -> None:
        self.wb = xlsxwriter.Workbook(str(path), {
            "default_format_properties": {"font_name": "Calibri", "font_size": 10}})
        self.ws = {name: self.wb.add_worksheet(name) for name in SHEETS}
        self.cells: dict[tuple[str, int, int], list] = {}  # (sheet, row, col) -> [value, style]
        self.rows: dict[str, dict[str, int]] = {name: {} for name in SHEETS}
        self.year_cols: list[str] = []
        self.current_col: str | None = None
        self._formats: dict = {}
        self._results: dict = {}
        for name, ws in self.ws.items():
            ws.hide_gridlines(2)
            ws.set_tab_color(TAB_COLOURS[name])

    def ref(self, key: str, col: str, sheet: str | None = None) -> str:
        if sheet is None:
            sheet = next(s for s in STATEMENTS if key in self.rows[s])
        return f"'{sheet}'!{col}{self.rows[sheet][key]}"

    def put(self, sheet: str, row: int, col: int, value=None, **style) -> None:
        cell = self.cells.setdefault((sheet, row, col), [None, {}])
        if value is not None:
            cell[0] = value
        cell[1].update(style)

    def style(self, sheet: str, row: int, cols: range, **style) -> None:
        for c in cols:
            self.put(sheet, row, c, **style)

    def guarded(self, sheet, row, col, expr, required, fallback='""', **style) -> None:
        """=IF(COUNT(inputs)<N, fallback, IFERROR(expr, fallback)): an empty input gives
        a blank, never Excel's empty-cell-as-zero result."""
        required = list(dict.fromkeys(required))
        formula = (f"=IF(COUNT({','.join(required)})<{len(required)},{fallback},"
                   f"IFERROR({expr},{fallback}))") if required else f"={expr}"
        self.put(sheet, row, col, formula, **style)

    def _format(self, style: dict):
        key = tuple(sorted(style.items()))
        if key not in self._formats:
            self._formats[key] = self.wb.add_format(
                {"font_name": "Calibri", "font_size": 10, "font_color": TEXT,
                 "valign": "vcenter", **style})
        return self._formats[key]

    def value(self, sheet: str, row: int, col: int):
        cell = self.cells.get((sheet, row, col))
        if cell is None:
            return None
        v = cell[0]
        if _is_formula(v):
            key = (sheet, row, col)
            if key not in self._results:
                self._results[key] = XLError("#REF!")  # circular reference guard
                self._results[key] = Evaluator(self.value).evaluate(v, sheet)
            return self._results[key]
        return v

    def close(self) -> list[tuple[str, str, str]]:
        """Write all cells; returns any formula whose result is an Excel error."""
        errors = []
        for (sheet, row, col), (v, style) in sorted(self.cells.items()):
            ws, fmt, r, c = self.ws[sheet], self._format(style), row - 1, col - 1
            if _is_formula(v):
                result = self.value(sheet, row, col)
                if isinstance(result, XLError):
                    errors.append((sheet, xl_rowcol_to_cell(r, c), result.code))
                    result = result.code
                if isinstance(result, date):  # Excel stores dates as day numbers
                    result = (result - date(1899, 12, 30)).days
                ws.write_formula(r, c, v, fmt, "" if result is None else result)
            elif isinstance(v, date):
                ws.write_datetime(r, c, v, fmt)
            elif v is None:
                ws.write_blank(r, c, None, fmt)
            elif isinstance(v, Text) and v[:1] in ("=", "{"):
                ws.write_string(r, c, v, fmt)
            else:
                ws.write(r, c, v, fmt)
        self.wb.close()
        _mark_blank_results(Path(self.wb.filename))
        return errors


_BLANK_RESULT = re.compile(r'<c (r="[A-Z]+\d+"(?: s="\d+")?)><f>((?:(?!</f>).)*)</f><v></v></c>')


def _mark_blank_results(path: Path) -> None:
    """XlsxWriter stores an empty formula result without a type, and previews then
    show 0. Mark those results as (empty) text, which is what Excel itself writes."""
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = _BLANK_RESULT.sub(r'<c \1 t="str"><f>\2</f><v></v></c>',
                                         data.decode()).encode()
            dst.writestr(info, data)
    shutil.move(tmp, path)
