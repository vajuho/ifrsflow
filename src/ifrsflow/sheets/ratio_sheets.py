from __future__ import annotations

from xlsxwriter.utility import xl_col_to_name

from ifrsflow.company_data import RESTATABLE, CompanyData
from ifrsflow.ltm import LTM, OLD, PRIOR, QUARTER_DIVIDEND
from ifrsflow.ratios import RATIO_LIST, VALUATION_LIST, Ctx, Ratio
from ifrsflow.sheets.gaps import MISSING_INPUTS, missing_inputs
from ifrsflow.sheets.layout import (
    fitted_width,
    header_row,
    row_lines,
    sheet_title,
    table_columns,
)
from ifrsflow.workbook import (
    BALANCE,
    CASHFLOW,
    GREY,
    INCOME,
    LIGHT,
    MARKET,
    NAVY,
    RATIOS,
    VALUATION,
    WARNING,
    Book,
    pt_to_px,
)

YEAR_WIDTH, LATEST_WIDTH = 74, 106  # points, on the Valuation sheet
# Ratios that a bank or an insurer never has, and those it has only if the statements have these rows
NEVER_FOR_BANKS = {"net_gearing", "net_debt", "ev", "ev_ebitda", "ev_ebit", "ev_sales", "fcf_yield",
                   "cash_conversion", "net_debt_ebitda"}
SELDOM_FOR_BANKS = {
    "gross_margin": {"gross_profit"}, "ebitda_margin": {"ebitda"}, "ebitda_growth": {"ebitda"},
    "operating_margin": {"operating_income"}, "interest_coverage": {"operating_income"},
    "current_ratio": {"current_assets"}, "quick_ratio": {"current_assets", "inventories"},
}


def _suitable(book: Book, data: CompanyData, ratios: list[Ratio]) -> list[Ratio]:
    if not data.financial:
        return ratios
    rows = {*book.rows[INCOME], *book.rows[BALANCE]}
    return [x for x in ratios
            if x.key not in NEVER_FOR_BANKS and SELDOM_FOR_BANKS.get(x.key, set()) <= rows]


# The later changes of figures that are behind the ratios on the sheet
def _restated(data: CompanyData) -> list[str]:
    unused = {*data.left_blank, *(["operating_cash_flow"] if data.financial else [])}
    names = tuple(f"{RESTATABLE[key]} was changed" for key in unused if key in RESTATABLE)
    return [note for note in data.restated if not note.startswith(names)]


def write_ratios(book: Book, data: CompanyData) -> list[Ratio]:
    ratios = [x for x in _suitable(book, data, RATIO_LIST)
              if x.key != "adjusted_net_gearing" or "adjusted_net_debt" in book.rows[BALANCE]]
    ltm_note = (" LTM = last twelve months; the last two columns are the same months one and five "
                "years earlier, for comparison." if data.ltm else "")
    _ratio_sheet(book, RATIOS, ratios, "Ratios",
                 "Every value is a formula: click a cell to see the calculation. The Ratio "
                 f"definitions sheet explains the ratios.{ltm_note}",
                 [data.label(p) for p in data.periods],
                 [_context(book, data, p) for p in data.periods])
    notes_from = max(book.rows[RATIOS].values()) + 2
    for r, note in enumerate(_restated(data), start=notes_from):
        book.put(RATIOS, r, 1, f"Note: {note}", italic=True, font_color=GREY, font_size=9)
    return ratios


# Returns the ratios shown, and the cells behind the Latest column
def write_valuation(book: Book, data: CompanyData, prices: dict) -> tuple[list[Ratio], Ctx]:
    ratios = [x for x in _suitable(book, data, VALUATION_LIST)
              if x.key != "dividend_yield_now" or QUARTER_DIVIDEND in book.rows[CASHFLOW]]
    price_date = prices.get("latest", {}).get("retrieved")
    latest_label = f"Latest ({price_date.isoformat()})" if price_date else "Latest"
    columns = [*((str(fy), fy) for fy in data.years), ("latest", data.newest)]
    contexts = [_context(book, data, period, price_key) for price_key, period in columns]
    folded = [prices.get(str(fy), {}).get("price") is None for fy in data.years]
    _ratio_sheet(book, VALUATION, ratios, "Valuation",
                 f"Latest = latest price with {data.period_name(data.newest)}, {data.newest_report}."
                 + (" Years without a price are folded: click +." if any(folded) else ""),
                 [*data.years, latest_label], contexts)
    folded.append(False)  # Latest is always in view
    _set_columns(book, folded)

    row = book.rows[VALUATION]["missing_inputs"] = max(book.rows[VALUATION].values()) + 2
    lines, cells, in_view = 0.0, [], []
    for c, ((price_key, period), ctx, fold) in enumerate(zip(columns, contexts, folded), start=3):
        text = missing_inputs(book, data, ctx, price_key, period)
        book.put(VALUATION, row, c, text, text_wrap=True, valign="top", font_size=8,
                 font_color=WARNING)
        cells.append(f"{xl_col_to_name(c - 1)}{row}")
        if not fold:
            in_view.append(cells[-1])
            width = pt_to_px(LATEST_WIDTH if price_key == "latest" else YEAR_WIDTH)
            lines = max(lines, fitted_width([book.result(text, VALUATION)]) / width)
    book.put(VALUATION, row, 1, f'=IF({"&".join(in_view)}<>"","{MISSING_INPUTS}",'
                                f'IF({"&".join(cells)}="","","Missing inputs (in the folded years)"))',
             bold=True, valign="top")
    book.ws[VALUATION].set_row(row - 1, min(400, 12 * (int(lines) + 2)))
    return ratios, contexts[-1]


def _context(book: Book, data: CompanyData, period: int | str, price_key: str | None = None) -> Ctx:
    column = dict(zip(data.periods, book.year_cols))
    price = f"'{MARKET}'!H{book.rows[MARKET][price_key]}" if price_key else None
    if period in (PRIOR, OLD):  # nothing earlier to compare with
        return Ctx(book, column[period], None, None, price)
    if period == LTM:
        before, five_back, year = PRIOR, OLD, data.years[-1] + 1
    else:
        before, five_back, year = period - 1, period - 5, period
    three_before = tuple(column[fy] for fy in range(year - 3, year) if fy in column)
    return Ctx(book, column[period], column.get(before), column.get(five_back), price, three_before,
               buybacks_unknown=period == LTM and data.buybacks_unknown)


def _ratio_sheet(book: Book, sheet: str, ratios: list[Ratio], title: str, subtitle: str,
                 headers: list, contexts: list[Ctx]) -> None:
    sheet_title(book, sheet, title, subtitle)
    header_row(book, sheet, 4, ["Ratio", "Tunnusluku", *headers])
    ncols = 2 + len(headers)
    row, section = 5, None
    for ratio in ratios:  # rows first: a formula may refer to a row further down
        if ratio.section != section:
            section = ratio.section
            book.style(sheet, row, range(1, ncols + 1), bg_color=LIGHT)
            book.put(sheet, row, 1, section, bold=True, font_color=NAVY)
            row += 1
        book.rows[sheet][ratio.key] = row
        row += 1
    for ratio in ratios:
        r = book.rows[sheet][ratio.key]
        book.put(sheet, r, 1, ratio.en, indent=1)
        book.put(sheet, r, 2, ratio.fi, italic=True, font_color=GREY, indent=1)
        for j, ctx in enumerate(contexts):
            book.current_col = xl_col_to_name(2 + j)
            style = {"num_format": ratio.fmt, "align": "right"}
            if formula := ratio.calc(ctx):
                book.guarded(sheet, r, 3 + j, *formula, **style)
            else:
                book.put(sheet, r, 3 + j, **style)
    row_lines(book, sheet, 5, row - 1, ncols)
    table_columns(book, sheet, 2, len(headers))


# Folded columns open with Excel's + button, which is above the next column
def _set_columns(book: Book, folded: list[bool]) -> None:
    for j, fold in enumerate(folded):
        options = {"level": 1, "hidden": True} if fold else {}
        if not fold and j > 0 and folded[j - 1]:
            options = {"collapsed": True}
        # the heading of Latest has a date
        width = LATEST_WIDTH if j == len(folded) - 1 else YEAR_WIDTH
        book.ws[VALUATION].set_column_pixels(2 + j, 2 + j, pt_to_px(width), None, options)
