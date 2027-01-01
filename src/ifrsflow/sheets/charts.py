from __future__ import annotations

from xlsxwriter.utility import xl_col_to_name

from ifrsflow.company_data import CompanyData
from ifrsflow.sheets.layout import is_number
from ifrsflow.sheets.statements import CHART_LABEL
from ifrsflow.workbook import (
    ACCENT,
    BORDER,
    CASHFLOW,
    GRIDLINE,
    INCOME,
    NAVY,
    PALE,
    PER_SHARE,
    RATIOS,
    SUMMARY,
    Book,
    pt_to_px,
)

SUMMARY_WIDTHS = [240, 130, 130, 130, 130, 130]  # points
CHART_GAP, CHART_HEIGHT = 10, 260
HEADER_HEIGHT, LINE_HEIGHT = 22, 18  # of the blocks on the Summary
DEEP_LOSS = -2  # the margins chart starts after the last margin below this
FONT = {"name": "Calibri", "size": 9}

AMOUNTS, PERCENT = "amounts", "percent"
# Title, type, what is on the axis, and the series as (sheet, row, colour). Net income has the same
# colour in all of them.
CHARTS = [
    ("Revenue and net income", "column", AMOUNTS,
     [(INCOME, "revenue", NAVY), (INCOME, "net_income", ACCENT)]),
    ("Margins", "line", PERCENT,
     [(RATIOS, "gross_margin", PALE), (RATIOS, "operating_margin", NAVY),
      (RATIOS, "net_margin", ACCENT)]),
    ("Net income and free cash flow", "column", AMOUNTS,
     [(INCOME, "net_income", ACCENT), (CASHFLOW, "free_cash_flow", NAVY)]),
]
OPTIONAL_SERIES = {"gross_margin", "operating_margin"}  # IFRS companies and banks may lack them


# From the first period since which every series has a number. Excel would draw the empty result of
# a formula as zero.
def _periods_drawn(book: Book, data: CompanyData, series: list[tuple]) -> list[int]:
    def complete(j: int) -> bool:
        return all(is_number(book.value(sheet, book.rows[sheet][key], 3 + j))
                   for sheet, key, _ in series)

    end = len(data.years)
    drawn = [end] if data.ltm and complete(end) else []
    for j in reversed(range(end)):
        if not complete(j):
            break
        drawn.insert(0, j)
    return drawn


def _cells(sheet: str, row: int, periods: list[int]) -> str:
    first, last = (xl_col_to_name(2 + j) for j in (periods[0], periods[-1]))
    return f"='{sheet}'!${first}${row}:${last}${row}"


def _chart(book: Book, title: str, kind: str, y_axis: dict, legend: bool = True):
    chart = book.wb.add_chart({"type": kind})
    line = {"color": BORDER}
    chart.set_title({"name": title,
                     "name_font": {**FONT, "size": 12, "bold": True, "color": NAVY}})
    chart.set_chartarea({"border": {"none": True}})
    chart.show_hidden_data()  # the labels of the periods are on a folded row
    chart.set_legend({"position": "bottom", "font": FONT} if legend else {"none": True})
    chart.set_x_axis({"num_font": FONT, "line": line, "label_position": "low"})  # below a loss
    chart.set_y_axis({"num_font": FONT, "line": line,
                      "major_gridlines": {"visible": True, "line": {"color": GRIDLINE}}, **y_axis})
    return chart


# None if there are not two periods with all the figures
def period_chart(book: Book, data: CompanyData, title: str, kind: str, axis: str,
                 series: list[tuple]):
    drawn = [line for line in series if line[1] not in OPTIONAL_SERIES]
    periods = _periods_drawn(book, data, drawn)
    if len(periods) < 2:
        return None
    for line in series:  # an optional one must reach as far as the others
        if line not in drawn:
            both = _periods_drawn(book, data, [*drawn, line])
            if len(both) > 1 and both[-1] == periods[-1]:
                drawn.append(line)
    periods = _periods_drawn(book, data, drawn)
    if axis == PERCENT:  # a start-up's first margins, such as −8000%, would flatten the others
        deep = [i for i, j in enumerate(periods) if any(
            book.value(sheet, book.rows[sheet][key], 3 + j) < DEEP_LOSS for sheet, key, _ in drawn)]
        if deep and len(periods) - deep[-1] > 2:
            periods = periods[deep[-1] + 1:]

    def values(sheet: str, key: str) -> list:
        return [book.value(sheet, book.rows[sheet][key], 3 + j) for j in periods]

    if axis == PERCENT:
        unit, y_axis = "% of revenue", {"num_format": "0%"}
    elif max(abs(value) for sheet, key, _ in drawn for value in values(sheet, key)) < 10_000:
        unit, y_axis = f"{data.currency} m", {"num_format": "#,##0"}
    else:
        unit = f"{data.currency} bn"
        y_axis = {"display_units": "thousands", "display_units_visible": False,
                  "num_format": "#,##0"}
    if data.ltm and periods[-1] < len(data.years):  # a figure of the last twelve months is blank
        unit += f", to FY{data.years[-1]}"

    chart = _chart(book, f"{title} ({unit})", kind, y_axis)
    for sheet, key, colour in (line for line in series if line in drawn):
        row = book.rows[sheet][key]
        if kind == "column":
            look = {"fill": {"color": colour}, "border": {"none": True}, "gap": 60}
        else:
            look = {"line": {"color": colour, "width": 2},
                    "marker": {"type": "circle", "size": 5, "fill": {"color": colour},
                               "border": {"color": colour}}}
        chart.add_series({
            "name": [sheet, row - 1, 0], "values": _cells(sheet, row, periods),
            "categories": _cells(CASHFLOW, book.rows[CASHFLOW][CHART_LABEL], periods),
            # what Excel shows before it reads the cells
            "values_data": values(sheet, key), "categories_data": values(CASHFLOW, CHART_LABEL),
            **look})
    return chart


# The share price, on row `first`, next to the estimates below it. None if there is no price or no
# estimate.
def fair_value_chart(book: Book, data: CompanyData, first: int, last: int):
    rows = [r for r in range(first, last + 1) if is_number(book.value(SUMMARY, r, 2))]
    if len(rows) < 2 or rows[0] != first:
        return None

    def cells(col: str) -> str:
        if rows == list(range(first, rows[-1] + 1)):
            return f"={SUMMARY}!${col}${first}:${col}${rows[-1]}"
        return f"=({','.join(f'{SUMMARY}!${col}${r}' for r in rows)})"

    chart = _chart(book, f"Share price and fair value ({data.currency})", "column",
                   {"visible": False, "major_gridlines": {"visible": False}, "min": 0},
                   legend=False)
    chart.add_series({
        "categories": cells("A"), "values": cells("B"), "gap": 60, "border": {"none": True},
        # what Excel shows before it reads the cells
        "categories_data": [book.value(SUMMARY, r, 1) for r in rows],
        "values_data": [book.value(SUMMARY, r, 2) for r in rows],
        "points": [{"fill": {"color": NAVY if r == first else ACCENT}} for r in rows],
        "data_labels": {"value": True, "num_format": PER_SHARE, "font": {**FONT, "bold": True}}})
    return chart


# The first charts go to the right of the blocks in `beside` (first row, height in points). Those
# that are left over go to row `below`, one under the other, at full width.
def place_charts(book: Book, charts: list, beside: list[tuple[int, float]], fair_value,
                 fair_value_place: tuple[int, float], below: int) -> None:
    def place(chart, row: int, x: float, width: float, height: float, y: float = 0) -> None:
        chart.set_size({"width": pt_to_px(width), "height": pt_to_px(height)})
        book.ws[SUMMARY].insert_chart(row - 1, 0, chart, {
            "x_offset": pt_to_px(x), "y_offset": pt_to_px(y), "object_position": 2})

    full = sum(SUMMARY_WIDTHS)
    right = sum(SUMMARY_WIDTHS[:2]) + CHART_GAP  # the blocks are two columns wide
    placed = [*zip(charts, beside), *([(fair_value, fair_value_place)] if fair_value else [])]
    for chart, (row, height) in placed:
        place(chart, row, right, full - right, height)
    for i, chart in enumerate(charts[len(beside):]):
        place(chart, below, 0, full, CHART_HEIGHT, y=i * (CHART_HEIGHT + CHART_GAP))
