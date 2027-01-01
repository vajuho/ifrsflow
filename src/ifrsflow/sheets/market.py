from __future__ import annotations

from ifrsflow.company_data import CompanyData
from ifrsflow.sheets.layout import fitted_width, header_row, row_lines, sheet_title
from ifrsflow.sheets.statements import split_name
from ifrsflow.workbook import (
    DATE,
    GREY,
    INPUT_BLUE,
    INPUT_FILL,
    MARKET,
    PER_SHARE,
    YEAR,
    Book,
    Text,
    pt_to_px,
)
from ifrsflow.xlformula import day_number


def write_market_data(book: Book, data: CompanyData, prices: dict) -> None:
    s, ccy = MARKET, data.currency
    works = "works at once"
    if prices.get("latest", {}).get("price") is None:
        works += " on the Valuation sheet"  # the Summary has no rows for it
    sheet_title(book, s, "Market data",
                f"Share prices come from the prices file. One typed here (a blue cell) {works}, but is "
                "lost when the workbook is made again.")
    header_row(book, s, 4, ["Fiscal year", "Fiscal year end", "Share price at FY end", "Currency",
                            "Source", "Price date", f"FX rate to {ccy}", f"Price in {ccy}",
                            "Split since last report",
                            *(["Shares per ADR"] if data.may_have_adrs else [])])
    book.style(s, 4, range(4, 7), align="left")  # currency, source and date are text
    keys = [*map(str, data.years), "latest"]
    book.rows[s].update({key: r for r, key in enumerate(keys, start=5)})
    for key in keys:
        _price_row(book, data, key, prices.get(key, {}))
    row_lines(book, s, 5, 4 + len(keys), 9 + data.may_have_adrs)

    notes_from = 6 + len(keys)
    if data.ltm_split not in (None, 1):
        book.put(s, notes_from, 1,
                 f"The shares were split {split_name(data.ltm_split)} before the newest report. The "
                 f"latest price is used only if its date is {data.newest_filed} or later, so that it "
                 "is surely a price after the split.", bold=True, font_size=9)
        notes_from += 1
    notes = [
        ("Use the closing price as traded on that day (not split-adjusted), so it matches the "
         "per-share figures as first reported."),
        (f"A price in another currency than {ccy} needs the FX rate (1 unit of the price currency in "
         f"{ccy})."),
        ("If the shares were split between the fiscal year end and the annual report, divide the "
         "year-end price by the split ratio, because the report's figures are per new share."),
        (f"Latest row: if the shares were split after the newest report used ({data.newest_report}), "
         "enter the split (e.g. 10 for 10:1) under 'Split since last report'."),
    ]
    if data.may_have_adrs:
        notes.append("In the US the share may be traded as ADRs, and one ADR can stand for several "
                     "shares (TSMC: 5). For the price of an ADR, enter how many.")
    for r, note in enumerate(notes, start=notes_from):
        book.put(s, r, 1, note, italic=True, font_color=GREY, font_size=9)

    sources = [book.value(s, r, 5) or "" for r in range(4, 5 + len(keys))]
    for c, width in enumerate([70, 90, 120, 60, 240, 80, 90, 90, 110, 90]):
        pixels = fitted_width(sources, width) if c == 4 else pt_to_px(width)
        book.ws[s].set_column_pixels(c, c, pixels)
    book.ws[s].freeze_panes(4, 0)


def _price_row(book: Book, data: CompanyData, key: str, given: dict) -> None:
    s, r, ccy, latest = MARKET, book.rows[MARKET][key], data.currency, key == "latest"
    price, source = given.get("price"), given.get("source")
    left, right = ({"font_color": INPUT_BLUE, "align": side} for side in ("left", "right"))
    book.put(s, r, 1, "Latest" if latest else int(key), num_format=YEAR, align="left", bold=latest)
    book.put(s, r, 2, None if latest else data.year_end.get(int(key)), num_format=DATE, align="left")
    book.put(s, r, 3, price, num_format=PER_SHARE, **right)
    if price is None:
        book.put(s, r, 3, bg_color=INPUT_FILL)
    book.put(s, r, 4, Text(given.get("currency") or ccy), font_color=INPUT_BLUE)
    book.put(s, r, 5, Text(source) if source else None, font_color=INPUT_BLUE)
    book.put(s, r, 6, given.get("retrieved"), num_format=DATE, **left)
    book.put(s, r, 7, given.get("fx_rate"), num_format="0.0000", **right)

    amount, currency, rate = f"C{r}", f"D{r}", f"G{r}"
    if data.may_have_adrs:
        book.put(s, r, 10, given.get("shares_per_adr"), num_format="0.####", **right)
        amount += f"/IF(COUNT(J{r})=1,J{r},1)"
    if latest:  # a price after a split, put back on the last report's share basis
        split = f"I{r}"
        book.put(s, r, 9, given.get("split"), num_format="0.##", **right)
        used = f"COUNT({split})=1"
        if data.ltm_split not in (None, 1):  # the newest report counts this split already
            used = f"AND({used},ABS(N({split})/{data.ltm_split:g}-1)>0.01)"
        amount += f"*IF({used},{split},1)"
    # EXACT, because = would take GBp (pence) for GBP
    converted = f'IF(EXACT({currency},"{ccy}"),{amount},IF(COUNT({rate})<1,"",{amount}*{rate}))'
    if latest and (doubt := split_doubt(book, data)):
        converted = f'IF({doubt[0]},"",{converted})'
    book.put(s, r, 8, f'=IF(COUNT(C{r})<1,"",{converted})', num_format=PER_SHARE, align="right")


# When the latest price may be on another share basis than the figures: the condition for a
# formula, and the reason. None if the shares were not split.
def split_doubt(book: Book, data: CompanyData) -> tuple[str, str] | None:
    row = book.rows[MARKET]["latest"]
    if data.ltm_split == 1:
        return None
    if data.ltm_split is None:
        return (f"COUNT('{MARKET}'!I{row})=1",
                ("the reports do not show whether they already count the split typed on the Market "
                 "data sheet"))
    return (f"N('{MARKET}'!F{row})<{day_number(data.newest_filed)}",  # no date counts as old
            (f"the latest price may be from before the {split_name(data.ltm_split)} share split: it "
             f"needs a date of {data.newest_filed} or later"))
