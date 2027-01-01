from __future__ import annotations

import re

from ifrsflow.company_data import RESTATABLE, CompanyData
from ifrsflow.models import Company
from ifrsflow.ratios import DERIVED_DEFINITIONS, Ratio
from ifrsflow.sheets.layout import (
    across,
    fitted_width,
    header_row,
    row_lines,
    sheet_title,
)
from ifrsflow.sheets.statements import item_names
from ifrsflow.workbook import (
    BALANCE,
    BORDER,
    DATE,
    DEFINITIONS,
    GREY,
    INCOME,
    SOURCES,
    TEXT,
    YEAR,
    Book,
    pt_to_px,
)

# Definitions of figures that a bank or an insurer has no rows for
NOT_FOR_BANKS = {"Free cash flow", "Graham value", "DCF value"}


def _defined(book: Book, data: CompanyData, name: str) -> bool:
    if name.startswith("LTM"):
        return bool(data.ltm)
    if name == "Adjusted net debt":
        return "adjusted_net_debt" in book.rows[BALANCE]
    if name == "EBITDA":
        return "ebitda" in book.rows[INCOME]
    return not data.financial or name not in NOT_FOR_BANKS


def write_definitions(book: Book, data: CompanyData, ratios: list[Ratio]) -> None:
    s = DEFINITIONS
    sheet_title(book, s, "How the ratios are calculated",
                "Average = (opening + closing balance) / 2; the first year uses the closing balance. "
                "A ratio is blank when it would be divided by zero or by a negative number, or when "
                "the previous year is missing.")
    header_row(book, s, 4, ["Ratio", "Tunnusluku", "Formula", "Kaava", "What it tells"],
               numeric_from=99)
    entries = [(x.en, x.fi, x.formula_en, x.formula_fi, x.tells_en) for x in ratios]
    entries += [entry for entry in DERIVED_DEFINITIONS if _defined(book, data, entry[0])]
    for r, entry in enumerate(entries, start=5):
        for c, text in enumerate(entry, start=1):
            finnish = c in (2, 4)
            book.put(s, r, c, text, text_wrap=True, valign="top", bold=c == 1, italic=finnish,
                     font_color=GREY if finnish else TEXT)
    row_lines(book, s, 5, 4 + len(entries), 5, height=None)  # Excel fits the heights to the text
    for c, width in enumerate([130, 150, 220, 190, 300]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(width))
    book.ws[s].freeze_panes(4, 0)


# "Debt FY2020: ..." and "Debt FY2021: ..." with the same text become one note, as do "LTM 9/2026:
# Revenue is blank: ..." and the other items that are blank for the same reason
def _grouped(notes: list[str]) -> list[str]:
    groups: dict[tuple[str, str], list[str]] = {}
    for note in notes:
        found = (re.match(r"(Debt )([^:]+)(: .*)", note)
                 or re.match(r"(LTM [^:]+: )(.+?)( is blank: .*)", note)
                 or re.match(r"(Interest-bearing debt )(.+?)( is left blank: .*)", note))
        start, name, rest = found.groups() if found else (note, "", "")
        groups.setdefault((start, rest), []).append(name)
    grouped = []
    for (start, rest), names in groups.items():
        if len(names) > 1:
            rest = rest.replace(" is blank", " are blank", 1)
        grouped.append(f"{start}{', '.join(names)}{rest}")
    return grouped


def write_sources(book: Book, company: Company, data: CompanyData) -> None:
    s = SOURCES
    about = [("company id", company.company_id), ("LEI", company.lei), ("country", company.country),
             ("accounting standard", company.accounting_standard)]
    sheet_title(book, s, "Where each number comes from",
                f"{company.name}: {', '.join(f'{name} {value}' for name, value in about if value)}.")
    changed = tuple(f"{RESTATABLE[key]} was changed" for key in data.left_blank if key in RESTATABLE)
    notes = _grouped([note for note in data.notes if not note.startswith(changed)])
    top = 4 + len(notes) + bool(notes)
    headers = ["Fiscal year", "Period end", "Item", "Value", "Unit", "Filing", "Form", "Filed",
               "XBRL tag"]
    header_row(book, s, top, headers, numeric_from=99)
    book.style(s, top, range(4, 5), align="right")
    names = item_names()
    day, grey = {"num_format": DATE, "align": "left"}, {"font_color": GREY}
    for r, source in enumerate(data.sources, start=top + 1):
        period, period_end, item, value, unit, tag, filing, form, filed = source
        cells = [(data.label(period), {"num_format": YEAR, "align": "left"}),
                 (period_end, day),
                 (names.get(item, item.replace("_", " ").capitalize()), {}),
                 (value, {"num_format": "#,##0.00" if "/" in unit else "#,##0"}),
                 (unit, {"indent": 1}), (filing, grey), (form, {}), (filed, day), (tag, grey)]
        for c, (content, style) in enumerate(cells, start=1):
            book.put(s, r, c, content, bottom=1, bottom_color=BORDER, **style)
    book.style(s, top, range(5, 6), indent=1)
    widths = []
    for c, minimum in enumerate([70, 80, 170, 110, 55, 190, 45, 80, 300], start=1):
        rows = range(top, top + 1 + len(data.sources)) if c in (3, 5, 6, 9) else []
        widths.append(fitted_width(["", *(book.value(s, r, c) for r in rows)], minimum))
        book.ws[s].set_column_pixels(c - 1, c - 1, widths[-1])
    for r, note in enumerate(notes, start=4):  # not over the wide last column
        across(book, s, r, sum(widths[:-1]), len(headers) - 1, f"Note: {note}", font_color=GREY)
