from __future__ import annotations

import re
import shutil
import zipfile
from datetime import date
from pathlib import Path

import xlsxwriter
from xlsxwriter.utility import xl_rowcol_to_cell

from ifrsflow.xlformula import Evaluator, XLError, day_number

NAVY, ACCENT, PALE, LIGHT = "#1F3A5F", "#2E75B6", "#8FB8DE", "#EAF1F8"
BORDER, GREY, TEXT, WHITE = "#D0D7E2", "#6B7280", "#1F2937", "#FFFFFF"
GRIDLINE = "#E5E7EB"
INPUT_BLUE, INPUT_FILL = "#0000FF", "#FFF2CC"
WARNING = "#9C2A00"

# Negative numbers have a minus sign and no colour: red is for warnings only
AMT = '#,##0;-#,##0;"–"'
PCT = '0.0%;-0.0%;"–"'
MULT = '0.00"x";-0.00"x";"–"'
MULT1 = '0.0"x";-0.0"x";"–"'
PER_SHARE = "#,##0.00"
YEAR = "0"
DATE = "yyyy-mm-dd"

SUMMARY, INCOME, BALANCE, CASHFLOW = "Summary", "Income statement", "Balance sheet", "Cash flow"
RATIOS, VALUATION, DEFINITIONS = "Ratios", "Valuation", "Ratio definitions"
DCF, MARKET, SOURCES = "DCF", "Market data", "Sources"
SHEETS = [SUMMARY, INCOME, BALANCE, CASHFLOW, RATIOS, VALUATION, DCF, DEFINITIONS, MARKET, SOURCES]
TWELVE = "Last 12 months"  # only when there are interim reports; after the statements
STATEMENTS = (INCOME, BALANCE, CASHFLOW)
TAB_COLOURS = {SUMMARY: NAVY, INCOME: ACCENT, BALANCE: ACCENT, CASHFLOW: ACCENT,
               TWELVE: ACCENT, RATIOS: ACCENT, VALUATION: ACCENT, DCF: ACCENT,
               DEFINITIONS: "#7F8C9D", MARKET: "#7F8C9D", SOURCES: "#7F8C9D"}


def pt_to_px(pt: float) -> int:
    return round(pt * 4 / 3)


# Text typed by the user: never a formula, even if it starts with "="
class Text(str):
    pass


def _is_formula(value) -> bool:
    return isinstance(value, str) and value.startswith("=") and not isinstance(value, Text)


# Collects the cells and writes them on close, after calculating every formula
class Book:
    def __init__(self, path: Path, twelve_months: bool = False, dcf: bool = True) -> None:
        self.wb = xlsxwriter.Workbook(str(path), {
            "default_format_properties": {"font_name": "Calibri", "font_size": 10}})
        sheets = [name for name in SHEETS if dcf or name != DCF]
        if twelve_months:
            sheets.insert(sheets.index(CASHFLOW) + 1, TWELVE)
        self.ws = {name: self.wb.add_worksheet(name) for name in sheets}
        self.cells: dict[tuple[str, int, int], list] = {}  # (sheet, row, col) -> [value, style]
        self.rows: dict[str, dict[str, int]] = {name: {} for name in [*SHEETS, TWELVE]}
        self.year_cols: list[str] = []  # a column per period of the statements
        self.newest_col = ""            # of them, the last twelve months or the last fiscal year
        self.latest_col = ""            # the column of the latest price on the Valuation sheet
        self.current_col = ""           # the column of the ratio sheet that is being written
        self._formats: dict = {}
        self._results: dict = {}
        for name, ws in self.ws.items():
            ws.hide_gridlines(2)
            ws.set_tab_color(TAB_COLOURS[name])

    def ref(self, key: str, col: str, sheet: str | None = None) -> str:
        if sheet is None:
            sheet = next(s for s in STATEMENTS if key in self.rows[s])
        return f"'{sheet}'!{col}{self.rows[sheet][key]}"

    # The newest figure of the statements
    def newest(self, key: str) -> str:
        return self.ref(key, self.newest_col)

    # A figure in the Latest column of the Valuation sheet
    def latest(self, key: str) -> str:
        return self.ref(key, self.latest_col, VALUATION)

    def put(self, sheet: str, row: int, col: int, value=None, **style) -> None:
        cell = self.cells.setdefault((sheet, row, col), [None, {}])
        if value is not None:
            cell[0] = value
        cell[1].update(style)

    def style(self, sheet: str, row: int, cols: range, **style) -> None:
        for c in cols:
            self.put(sheet, row, c, **style)

    # An empty input gives a blank, and not a result with the empty cell as zero
    def guarded(self, sheet, row, col, expr, required, fallback='""', **style) -> None:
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
                self._results[key] = XLError("#REF!")  # stays if the formula refers to itself
                self._results[key] = self.result(v, sheet)
            return self._results[key]
        return v

    # What a formula gives, without writing it. The cells it uses must be written already.
    def result(self, formula: str, sheet: str):
        return Evaluator(self.value).evaluate(formula, sheet)

    # Returns the formulas that give an Excel error
    def close(self) -> list[tuple[str, str, str]]:
        errors = []
        for (sheet, row, col), (v, style) in sorted(self.cells.items()):
            ws, fmt, r, c = self.ws[sheet], self._format(style), row - 1, col - 1
            if _is_formula(v):
                result = self.value(sheet, row, col)
                if isinstance(result, XLError):
                    errors.append((sheet, xl_rowcol_to_cell(r, c), result.code))
                    result = result.code
                if isinstance(result, date):
                    result = day_number(result)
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


# XlsxWriter gives an empty result no type, and previews then show 0. Excel itself writes such
# results as text.
def _mark_blank_results(path: Path) -> None:
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = _BLANK_RESULT.sub(r'<c \1 t="str"><f>\2</f><v></v></c>',
                                         data.decode()).encode()
            dst.writestr(info, data)
    shutil.move(tmp, path)
