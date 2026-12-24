"""Excel export: one styled workbook per company.

Sheets: Summary, Income statement, Balance sheet, Cash flow, Ratios, Valuation,
Ratio definitions, Market data, Sources. Every derived number is a live Excel
formula built from a key -> row lookup per sheet (rows shift when items are
added, so no row number is hard-coded). Each formula is also stored with its
result, computed by xlformula, so previews show numbers.
"""
from __future__ import annotations

import logging
from pathlib import Path

import duckdb
from xlsxwriter.utility import xl_col_to_name

from ifrsflow.company_data import PER_SHARE_ITEMS, CompanyData, load_company
from ifrsflow.debt import DEBT_ITEMS
from ifrsflow.models import Company
from ifrsflow.pricefile import load_prices
from ifrsflow.ratios import (
    DERIVED_DEFINITIONS,
    KEY_FIGURES,
    RATIO_LIST,
    VALUATION_FIGURES,
    VALUATION_LIST,
    Ctx,
    Ratio,
)
from ifrsflow.workbook import (
    AMT,
    BALANCE,
    BORDER,
    CASHFLOW,
    DATE,
    DEFINITIONS,
    GREY,
    GRIDLINE,
    INCOME,
    INPUT_BLUE,
    INPUT_FILL,
    LIGHT,
    MARKET,
    MULT,
    NAVY,
    PALETTE,
    PER_SHARE,
    RATIOS,
    SOURCES,
    SUMMARY,
    TEXT,
    VALUATION,
    WHITE,
    YEAR,
    Book,
    Text,
    pt_to_px,
)

log = logging.getLogger(__name__)

# Adjustments to net debt, shown where reported (ifrs-full tags only, see normalize.ITEMS)
NET_DEBT_ITEMS = ["deposits", "pension_liability", "pension_asset"]

# statement rows: (key, English, Finnish, style), style one of
# "" | "total" | "total_light" | "component" | "helper"
INCOME_ROWS = [
    ("revenue", "Revenue", "Liikevaihto", ""),
    ("cost_of_revenue", "Cost of revenue", "Myytyjä suoritteita vastaavat kulut", ""),
    ("gross_profit", "Gross profit", "Myyntikate", "total"),
    ("operating_income", "Operating income (EBIT)", "Liikevoitto (liiketulos)", "total"),
    ("depreciation_amortization", "Depreciation and amortisation", "Poistot", ""),
    ("ebitda", "EBITDA", "Käyttökate", "total"),
    ("interest_expense", "Interest expense (or finance costs)", "Korkokulut (tai rahoituskulut)", ""),
    ("pretax_income", "Profit before tax", "Tulos ennen veroja", ""),
    ("income_tax", "Income tax", "Tuloverot", ""),
    ("net_income", "Net income (owners of parent)", "Tilikauden tulos (emoyhtiön omistajat)",
     "total_light"),
]
COMPONENT_LABELS = {  # debt.DEBT_ITEMS
    "debt_noncurrent": ("of which non-current borrowings", "josta pitkäaikaiset lainat"),
    "debt_current": ("of which current portion of long-term borrowings",
                     "josta pitkäaikaisten lainojen lyhytaikainen osuus"),
    "debt_current_total": ("of which current borrowings", "josta lyhytaikaiset lainat"),
    "debt_total": ("of which long-term debt, total", "josta pitkäaikainen velka yhteensä"),
    "short_term_borrowings": ("of which short-term borrowings", "josta lyhytaikaiset lainat"),
    "commercial_paper": ("of which commercial paper", "josta yritystodistukset"),
    "other_short_term_borrowings": ("of which other short-term borrowings",
                                    "josta muut lyhytaikaiset lainat"),
    "loans_noncurrent": ("of which non-current loans", "josta pitkäaikaiset rahalaitoslainat"),
    "loans_current": ("of which current loans", "josta lyhytaikaiset rahalaitoslainat"),
    "bonds_noncurrent": ("of which non-current bonds", "josta pitkäaikaiset joukkovelkakirjat"),
    "bonds_current": ("of which current bonds", "josta lyhytaikaiset joukkovelkakirjat"),
    "other_borrowings_noncurrent": ("of which other non-current borrowings",
                                    "josta muut pitkäaikaiset lainat"),
    "other_borrowings_current": ("of which other current borrowings",
                                 "josta muut lyhytaikaiset lainat"),
    "fin_liab_noncurrent": ("of which non-current financial liabilities",
                            "josta pitkäaikaiset rahoitusvelat"),
    "fin_liab_current": ("of which current financial liabilities",
                         "josta lyhytaikaiset rahoitusvelat"),
    "other_fin_liab_noncurrent": ("of which other non-current financial liabilities",
                                  "josta muut pitkäaikaiset rahoitusvelat"),
    "other_fin_liab_current": ("of which other current financial liabilities",
                               "josta muut lyhytaikaiset rahoitusvelat"),
    "lease_noncurrent": ("of which non-current lease liabilities",
                         "josta pitkäaikaiset vuokrasopimusvelat"),
    "lease_current": ("of which current lease liabilities", "josta lyhytaikaiset vuokrasopimusvelat"),
    "lease_total": ("of which lease liabilities", "josta vuokrasopimusvelat"),
}
NET_DEBT_LABELS = {
    "deposits": ("Current deposits, loan receivables and investments",
                 "Lyhytaikaiset talletukset, lainasaamiset ja sijoitukset"),
    "pension_liability": ("Defined-benefit pension liabilities", "Eläkevelvoitteet"),
    "pension_asset": ("Defined-benefit pension assets", "Eläkesaamiset"),
}
NET_DEBT_ROW = ("net_debt", "Net debt", "Nettovelka", "total_light")
ADJUSTED_NET_DEBT_ROW = ("adjusted_net_debt", "Adjusted net debt", "Oikaistu nettovelka", "total")
BALANCE_ROWS = [
    ("cash", "Cash and cash equivalents", "Rahavarat", ""),
    ("inventories", "Inventories", "Vaihto-omaisuus", ""),
    ("current_assets", "Current assets", "Lyhytaikaiset varat", ""),
    ("total_assets", "Total assets", "Varat yhteensä (taseen loppusumma)", "total_light"),
    ("current_liabilities", "Current liabilities", "Lyhytaikainen vieras pääoma", ""),
    ("interest_bearing_debt", "Interest-bearing debt", "Korollinen vieras pääoma", ""),
    # the debt components the company reports are inserted here
    ("total_liabilities", "Total liabilities", "Vieras pääoma yhteensä", "total"),
    ("equity_parent", "Equity, owners of parent", "Emoyhtiön omistajien oma pääoma", ""),
    ("total_equity", "Total equity (incl. NCI)", "Oma pääoma yhteensä", "total"),
    ("total_liabilities_and_equity", "Total liabilities and equity", "Vastattavaa yhteensä",
     "total_light"),
]
CASHFLOW_ROWS = [
    ("operating_cash_flow", "Operating cash flow", "Liiketoiminnan rahavirta", ""),
    ("capex", "Capital expenditure", "Investoinnit käyttöomaisuuteen", ""),
    ("free_cash_flow", "Free cash flow", "Vapaa kassavirta", "total_light"),
    ("dividends_paid", "Dividends paid", "Maksetut osingot", ""),
    ("share_buybacks", "Share buybacks", "Omien osakkeiden takaisinostot", ""),
    ("eps_diluted", "Diluted EPS", "Tulos/osake (laimennettu)", ""),
    ("dividends_per_share", "Dividend per share", "Osinko/osake", ""),
    ("shares_diluted_avg", "Diluted shares (millions)", "Osakkeiden määrä, laimennettu (milj.)", ""),
    ("shares_outstanding", "Shares outstanding after year end (millions)",
     "Ulkona olevat osakkeet tilikauden jälkeen (milj.)", ""),
    ("market_cap_shares", "Shares for market cap (millions)",
     "Markkina-arvon osakemäärä (milj.)", "helper"),
    ("eps_next", "Diluted EPS as shown in next year's report",
     "Tulos/osake seuraavan vuoden raportissa", "helper"),
    ("split_step", "Share split before next year's report", "Osakesplit ennen seuraavaa raporttia",
     "helper"),
    ("split_factor", "Share-split factor (today's shares per share then)",
     "Osakesplit-kerroin (nykyisiä osakkeita per silloinen osake)", "helper"),
]


def _title(book: Book, sheet: str, title: str, subtitle: str) -> None:
    book.put(sheet, 1, 1, title, bold=True, font_size=18, font_color=NAVY)
    book.ws[sheet].set_row(0, 30)
    book.put(sheet, 2, 1, subtitle, italic=True, font_size=9, font_color=GREY)
    book.ws[sheet].set_row(2, 8)


def _header_row(book: Book, sheet: str, row: int, labels: list, numeric_from: int = 3) -> None:
    for i, label in enumerate(labels, start=1):
        book.put(sheet, row, i, label, bold=True, font_color=WHITE, bg_color=NAVY,
                 align="right" if i >= numeric_from else "left",
                 num_format=YEAR if isinstance(label, int) else "General")
    book.ws[sheet].set_row(row - 1, 22)


def _row_lines(book: Book, sheet: str, first: int, last: int, ncols: int,
               height: int | None = 18) -> None:
    """Thin separators between body rows and a medium navy line under the last row."""
    for r in range(first, last + 1):
        line = ({"bottom": 2, "bottom_color": NAVY} if r == last
                else {"bottom": 1, "bottom_color": BORDER})
        book.style(sheet, r, range(1, ncols + 1), **line)
        if height:
            book.ws[sheet].set_row(r - 1, height)


def _table_columns(book: Book, sheet: str, ncols: int, width: int = 62) -> None:
    ws = book.ws[sheet]
    ws.set_column_pixels(0, 0, pt_to_px(190))
    ws.set_column_pixels(1, 1, pt_to_px(200))
    ws.set_column_pixels(2, 1 + ncols, pt_to_px(width))
    ws.freeze_panes(4, 2)


def _statement_formulas(book: Book, data: CompanyData) -> dict:
    """key -> f(column index) -> (expression, required refs, fallback), or None to
    write the reported value instead."""
    cols = book.year_cols

    def r(key, j):
        return book.ref(key, cols[j])

    def gross_profit(j):
        if data.years[j] in data.values.get("gross_profit", {}):
            return None
        if not data.us_gaap:
            # IFRS companies with a real gross profit report it. Equinor's "cost of sales"
            # is purchases only, and its other costs are on separate lines.
            return '""', [], '""'
        return (f"{r('revenue', j)}-{r('cost_of_revenue', j)}",
                [r("revenue", j), r("cost_of_revenue", j)], '""')

    def interest_bearing_debt(j):
        components = [r(k, j) for k in DEBT_ITEMS if k in book.rows[BALANCE]]
        if not components:
            return '""', [], '""'
        refs = f"{components[0]}:{components[-1].split('!')[1]}"  # adjacent rows
        return f'IF(COUNT({refs})=0,"",SUM({refs}))', [], '""'

    def adjusted_net_debt(j):
        expr, rows = r("net_debt", j), book.rows[BALANCE]
        if "pension_liability" in rows:  # net deficit only; a surplus is not cash
            pa = f"-N({r('pension_asset', j)})" if "pension_asset" in rows else ""
            expr += f"+MAX(0,N({r('pension_liability', j)}){pa})"
        if "deposits" in rows:
            expr += f"-N({r('deposits', j)})"
        return expr, [r("net_debt", j)], '""'

    def shares_diluted_avg(j):
        """Where the share count is not tagged: net income / diluted EPS."""
        if data.years[j] in data.values.get("shares_diluted_avg", {}):
            return None
        ni, eps = r("net_income", j), r("eps_diluted", j)
        return f"{ni}/{eps}", [ni, eps], '""'

    def total_liabilities(j):
        if data.years[j] in data.values.get("total_liabilities", {}):
            return None
        tle, te = r("total_liabilities_and_equity", j), r("total_equity", j)
        mezzanine = data.get("temporary_equity", data.years[j])  # neither debt nor equity
        return f"{tle}-{te}" + (f"-{mezzanine!r}" if mezzanine else ""), [tle, te], '""'

    def split_factor(j):
        step = r("split_step", j)
        return (step if j == len(cols) - 1 else f"{step}*{r('split_factor', j + 1)}"), [], "1"

    return {
        "gross_profit": gross_profit,
        "ebitda": lambda j: (f"{r('operating_income', j)}+{r('depreciation_amortization', j)}",
                             [r("operating_income", j), r("depreciation_amortization", j)], '""'),
        "interest_bearing_debt": interest_bearing_debt,
        "net_debt": lambda j: (f"{r('interest_bearing_debt', j)}-{r('cash', j)}",
                               [r("interest_bearing_debt", j), r("cash", j)], '""'),
        "adjusted_net_debt": adjusted_net_debt,
        "total_liabilities": total_liabilities,
        "shares_diluted_avg": shares_diluted_avg,
        "market_cap_shares": lambda j: (
            (f'IF(COUNT({r("shares_outstanding", j)})=1,{r("shares_outstanding", j)},'
             f'{r("shares_diluted_avg", j)})'), [], '""'),
        "free_cash_flow": lambda j: (f"{r('operating_cash_flow', j)}-{r('capex', j)}",
                                     [r("operating_cash_flow", j), r("capex", j)], '""'),
        "split_factor": split_factor,
    }


def _statement(book: Book, sheet: str, rows: list[tuple], data: CompanyData, formulas: dict,
               subtitle: str) -> None:
    _title(book, sheet, sheet, subtitle)
    _header_row(book, sheet, 4, ["Item", "Suomeksi", *data.years])
    for key, en, fi, kind in rows:
        r = book.rows[sheet][key]
        total = kind.startswith("total")
        minor = kind in ("component", "helper")
        fill = {"bg_color": LIGHT} if kind == "total_light" else {}
        top = {"top": 1, "top_color": NAVY} if total else {}
        muted = {"italic": True, "font_color": GREY} if minor else {}
        indent = {"indent": 1} if minor else {}
        book.put(sheet, r, 1, en, bold=total, **fill, **top, **muted, **indent)
        book.put(sheet, r, 2, fi, italic=True, font_color=GREY, **fill, **top, **indent)
        fmt = PER_SHARE if key in PER_SHARE_ITEMS else MULT if key.startswith("split_") else AMT
        for j, fy in enumerate(data.years):
            style = dict(num_format=fmt, align="right", bold=total, **fill, **top, **muted)
            built = formulas[key](j) if key in formulas else None
            if built:
                book.guarded(sheet, r, 3 + j, *built, **style)
            else:
                book.put(sheet, r, 3 + j, data.values.get(key, {}).get(fy), **style)
    _row_lines(book, sheet, 5, 4 + len(rows), 2 + len(data.years))
    _table_columns(book, sheet, len(data.years))


def _ratio_sheet(book: Book, sheet: str, ratios: list[Ratio], title: str, subtitle: str,
                 headers: list, contexts: list[Ctx]) -> None:
    _title(book, sheet, title, subtitle)
    _header_row(book, sheet, 4, ["Ratio", "Tunnusluku", *headers])
    ncols = 2 + len(headers)
    row, section = 5, None
    for ratio in ratios:  # layout first: formulas may refer to rows further down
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
            built = ratio.calc(ctx)
            style = {"num_format": ratio.fmt, "align": "right"}
            if built:
                book.guarded(sheet, r, 3 + j, *built, **style)
            else:
                book.put(sheet, r, 3 + j, **style)
    _row_lines(book, sheet, 5, row - 1, ncols)
    _table_columns(book, sheet, len(headers), width=62 if sheet == RATIOS else 74)


def _definitions(book: Book) -> None:
    s = DEFINITIONS
    _title(book, s, "How the ratios are calculated / Miten tunnusluvut lasketaan",
           "Average = (opening + closing balance) / 2; the first year uses the closing balance. "
           "A ratio is blank when it would be divided by zero or by a negative number, or when "
           "the previous year is missing. Tunnusluku jää tyhjäksi, jos jakaja olisi nolla tai "
           "negatiivinen tai edellinen vuosi puuttuu. Keskiarvo = (vuoden alku + loppu) / 2; "
           "ensimmäisenä vuonna käytetään vuoden lopun arvoa.")
    _header_row(book, s, 4, ["Ratio", "Tunnusluku", "Formula", "Kaava", "What it tells",
                             "Mitä se kertoo"], numeric_from=99)
    entries = [(x.en, x.fi, x.formula_en, x.formula_fi, x.tells_en, x.tells_fi)
               for x in [*RATIO_LIST, *VALUATION_LIST]] + DERIVED_DEFINITIONS
    for i, entry in enumerate(entries, start=5):
        for j, text in enumerate(entry, start=1):
            finnish = j in (2, 4, 6)
            book.put(s, i, j, text, text_wrap=True, valign="top", bold=j == 1, italic=finnish,
                     font_color=GREY if finnish else TEXT)
    _row_lines(book, s, 5, 4 + len(entries), 6, height=None)  # autofit heights
    for c, w in enumerate([130, 150, 190, 190, 230, 260]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(w))
    book.ws[s].freeze_panes(4, 0)


def _market_data(book: Book, data: CompanyData, prices: dict) -> None:
    s, ccy = MARKET, data.currency
    _title(book, s, "Market data / Markkinatiedot",
           "Share prices are inputs (blue cells): type them in, or pass --prices. They are not "
           "in XBRL and are never estimated. Osakekurssit syötetään sinisiin soluihin.")
    _header_row(book, s, 4, ["Fiscal year", "Fiscal year end", "Share price at FY end",
                             "Currency", "Source", "Retrieved", f"FX rate to {ccy}",
                             f"Price in {ccy}", "Split since last report"])
    keys = [str(fy) for fy in data.years] + ["latest"]
    for i, key in enumerate(keys):
        r = 5 + i
        book.rows[s][key] = r
        p = prices.get(key, {})
        is_latest = key == "latest"
        book.put(s, r, 1, "Latest" if is_latest else int(key), num_format=YEAR, align="left",
                 bold=is_latest)
        book.put(s, r, 2, None if is_latest else data.year_end.get(int(key)), num_format=DATE,
                 align="left")
        price_style = {"font_color": INPUT_BLUE, "align": "right", "num_format": PER_SHARE}
        if p.get("price") is None:
            price_style["bg_color"] = INPUT_FILL
        book.put(s, r, 3, p.get("price"), **price_style)
        book.put(s, r, 4, Text(p.get("currency") or ccy), font_color=INPUT_BLUE)
        book.put(s, r, 5, Text(p["source"]) if p.get("source") else None, font_color=INPUT_BLUE)
        book.put(s, r, 6, p.get("retrieved"), font_color=INPUT_BLUE, num_format=DATE)
        book.put(s, r, 7, p.get("fx_rate"), font_color=INPUT_BLUE, num_format="0.0000",
                 align="right")
        price, currency, fx, split = f"C{r}", f"D{r}", f"G{r}", f"I{r}"
        amount = price
        if is_latest:  # a price after a split, put back on the last report's share basis
            book.put(s, r, 9, p.get("split"), font_color=INPUT_BLUE, num_format="0.##",
                     align="right")
            amount = f"{price}*IF(COUNT({split})=1,{split},1)"
        # EXACT, because = would take GBp (pence) for GBP
        converted = f'IF(EXACT({currency},"{ccy}"),{amount},IF(COUNT({fx})<1,"",{amount}*{fx}))'
        book.put(s, r, 8, f'=IF(COUNT({price})<1,"",{converted})', num_format=PER_SHARE,
                 align="right")
    _row_lines(book, s, 5, 4 + len(keys), 9)
    last = 6 + len(keys)
    for i, note in enumerate([
            ("Use the closing price as traded on that day (not split-adjusted), so it matches "
            "the per-share figures as first reported. / Käytä toteutunutta päätöskurssia, ei "
            "splitillä oikaistua."),
            (f"A price in another currency than {ccy} needs the FX rate (1 unit of the price "
             f"currency in {ccy})."),
            ("If the shares were split between the fiscal year end and the annual report, divide "
             "the year-end price by the split ratio, because the report's figures are per new "
             "share. / Jos osakkeille tehtiin split tilinpäätöspäivän ja raportin julkaisun "
             "välillä, jaa kurssi splitin suhdeluvulla."),
            ("Prices typed here are lost when the workbook is made again: keep them in the "
             "prices file. / Säilytä kurssit prices-tiedostossa; tähän kirjoitetut katoavat, "
             "kun työkirja tehdään uudelleen."),
            ("Latest row: if the shares were split after the last annual report, enter the "
            "split (e.g. 10 for 10:1) under 'Split since last report'.")]):
        book.put(s, last + i, 1, note, italic=True, font_color=GREY, font_size=9)
    for c, w in enumerate([70, 90, 120, 60, 240, 80, 90, 90, 110]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(w))
    book.ws[s].freeze_panes(4, 0)


def _sources(book: Book, data: CompanyData) -> None:
    s = SOURCES
    book.put(s, 1, 1, "Where each number comes from / Lähteet", bold=True, font_size=18,
             font_color=NAVY)
    book.ws[s].set_row(0, 30)
    book.ws[s].set_row(1, 8)
    _header_row(book, s, 3, ["Fiscal year", "Period end", "Item", "Value (units)", "Currency",
                             "XBRL tag", "Filing", "Form", "Filed"], numeric_from=4)
    r = 4
    for fy, period_end, item, value, unit, tag, filing, form, filed in data.sources:
        cells = [(fy, {"num_format": YEAR, "align": "left"}), (period_end, {"num_format": DATE}),
                 (item, {}), (value, {"num_format": "#,##0.00" if "/" in unit else "#,##0"}),
                 (unit, {}), (tag, {"font_color": GREY}), (filing, {"font_color": GREY}),
                 (form, {}), (filed, {"num_format": DATE})]
        for c, (v, st) in enumerate(cells, start=1):
            book.put(s, r, c, v, bottom=1, bottom_color=BORDER, **st)
        r += 1
    for note in data.notes:
        r += 1
        book.put(s, r, 1, f"Note: {note}", italic=True, font_color=GREY)
    for c, w in enumerate([70, 80, 170, 110, 55, 400, 190, 45, 75]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(w))
    book.ws[s].freeze_panes(3, 0)


def _chart_style(chart, title: str) -> None:
    chart.set_title({"name": title, "name_font": {"name": "Calibri", "size": 12, "bold": True,
                                                  "color": NAVY}})
    chart.set_chartarea({"border": {"none": True}})
    chart.set_legend({"position": "bottom", "font": {"name": "Calibri", "size": 9}})


def _axis(extra: dict | None = None, gridlines: bool = True) -> dict:
    axis = {"num_font": {"name": "Calibri", "size": 9}, "line": {"color": BORDER}}
    if gridlines:
        axis["major_gridlines"] = {"visible": True, "line": {"color": GRIDLINE}}
    return {**axis, **(extra or {})}


def _line_series(chart, sheet: str, row: int, ncols: int, colour: str) -> None:
    chart.add_series({"name": [sheet, row - 1, 0],
                      "categories": [sheet, 3, 2, 3, 1 + ncols],
                      "values": [sheet, row - 1, 2, row - 1, 1 + ncols],
                      "line": {"color": colour, "width": 2},
                      "marker": {"type": "circle", "size": 5, "fill": {"color": colour},
                                 "border": {"color": colour}}})


def _summary(book: Book, company: Company, data: CompanyData, latest_col: str) -> None:
    s, ws = SUMMARY, book.ws[SUMMARY]
    fy, last = data.years[-1], book.year_cols[-1]
    for c, w in enumerate([200, 105, 14, 14, 14, 14, 14, 170, 80]):
        ws.set_column_pixels(c, c, pt_to_px(w))

    book.put(s, 1, 1, company.name, bold=True, font_size=24, font_color=NAVY)
    ws.set_row(0, 36)
    book.put(s, 2, 1, '="Financial summary  ·  FY"&B9&"  ·  "&B7&"  ·  "&B8',
             italic=True, font_color=GREY)
    ws.set_row(1, 20)
    card = [("Company id", company.company_id), ("Ticker", company.ticker or ""),
            ("LEI", company.lei or ""), ("Country", company.country or ""),
            ("Accounting standard", company.accounting_standard or ""),
            ("Currency", f"{data.currency} millions"), ("Latest fiscal year", fy)]
    for i, (label, value) in enumerate(card, start=3):
        line = {"bottom": 1, "bottom_color": BORDER}
        book.put(s, i, 1, label, font_color=GREY, **line)
        book.put(s, i, 2, value, bold=True, align="right", **line,
                 **({"num_format": YEAR} if i == 9 else {}))

    def block(header: int, title: str, items: list[tuple[str, str, str]], light_from: int) -> int:
        book.style(s, header, range(1, 3), bg_color=NAVY)
        book.put(s, header, 1, title, bold=True, font_color=WHITE, font_size=11)
        ws.set_row(header - 1, 22)
        for i, (label, ref, fmt) in enumerate(items):
            r = header + 1 + i
            light = {"bg_color": LIGHT} if i >= light_from else {}
            line = {"bottom": 1, "bottom_color": NAVY if i == len(items) - 1 else BORDER}
            book.put(s, r, 1, label, **light, **line)
            book.guarded(s, r, 2, ref, [ref], bold=True, align="right", num_format=fmt,
                         **light, **line)
            ws.set_row(r - 1, 18)
        return header + 1 + len(items)

    key_items = [(label, book.ref(key, last, sheet), fmt) for label, sheet, key, fmt in KEY_FIGURES]
    after_key = block(11, f"Key figures FY{fy} / Avainluvut", key_items, light_from=5)
    m = book.rows[MARKET]["latest"]
    md = f"'{MARKET}'!"
    value_items = [("Price date / Kurssipäivä", f"{md}F{m}", DATE),
                   *((label, book.ref(key, latest_col, VALUATION), fmt)
                     for label, key, fmt in VALUATION_FIGURES)]
    after_value = block(after_key + 1, "Valuation (latest) / Arvostus", value_items, light_from=0)
    book.put(s, after_value, 1,
             f'=IF(COUNT({md}C{m})<1,"No latest share price yet: enter it on the Market data '
             f'sheet.",IF(COUNT({md}H{m})<1,"The latest price is in "&{md}D{m}&": enter the FX '
             f'rate on the Market data sheet.","Price source: "&{md}E{m}))',
             italic=True, font_color=GREY, font_size=8)
    gaps = f"'{VALUATION}'!{latest_col}{book.rows[VALUATION]['missing_inputs']}"
    book.put(s, after_value + 1, 1, f'=IF({gaps}="","","Blank because: "&{gaps})',
             italic=True, font_color="#9C2A00", font_size=8)

    # chart data (H:I), formulas into the statements
    book.style(s, 1, range(8, 10), bg_color=LIGHT)
    book.put(s, 1, 8, f"Chart data FY{fy} (formulas)", bold=True, font_color=NAVY)

    def b(key):
        return book.ref(key, last)

    # total liabilities is a formula (L&E − equity) where it is not reported
    noncurrent = (f"{b('total_liabilities')}-{b('current_liabilities')}",
                  [b("total_liabilities"), b("current_liabilities")])
    has_cost = data.get("cost_of_revenue", fy) is not None
    operating = (f"{b('revenue')}-{b('cost_of_revenue')}-{b('operating_income')}" if has_cost
                 else f"{b('revenue')}-{b('operating_income')}")
    blocks = [
        ("Assets / Varat", [
            ("Current assets", b("current_assets"), [b("current_assets")]),
            ("Non-current assets", f"{b('total_assets')}-{b('current_assets')}",
             [b("total_assets"), b("current_assets")])]),
        ("Funding / Rahoitus", [
            ("Current liabilities", b("current_liabilities"), [b("current_liabilities")]),
            ("Non-current liabilities", *noncurrent),
            ("Equity", b("total_equity"), [b("total_equity")])]),
        ("Where revenue went / Liikevaihdon jakautuminen", [
            *([("Cost of revenue", b("cost_of_revenue"), [b("cost_of_revenue")])]
              if has_cost else []),
            ("Operating expenses" if has_cost else "Operating costs", operating,
             [b("revenue"), b("operating_income")]
             + ([b("cost_of_revenue")] if has_cost else [])),
            ("Financial and other items", f"{b('operating_income')}-{b('pretax_income')}",
             [b("operating_income"), b("pretax_income")]),
            ("Income tax", b("income_tax"), [b("income_tax")]),
            ("Profit for the year", f"{b('pretax_income')}-{b('income_tax')}",
             [b("pretax_income"), b("income_tax")])]),
    ]
    line = {"bottom": 1, "bottom_color": BORDER}
    pies, r = [], 2
    for title, slices in blocks:
        book.put(s, r, 8, title, bold=True, font_color=NAVY, **line)
        book.put(s, r, 9, **line)
        first = r + 1
        for label, expr, required in slices:
            r += 1
            book.put(s, r, 8, label, font_color=GREY, **line)
            book.guarded(s, r, 9, f"MAX(0,{expr})", required, num_format=AMT,
                         align="right", font_color=GREY, **line)
        # a pie with a missing part would look complete (banks have no current assets)
        complete = all(isinstance(book.value(s, i, 9), (int, float)) for i in range(first, r + 1))
        pies.append((first, r) if complete else None)
        r += 1
    book.put(s, r, 8, "Negative slices are shown as 0 (MAX(0, ...)); see the statements.",
             italic=True, font_color=GREY, font_size=8)
    if (data.get("total_equity", fy) or 0) < 0:
        pies[1] = None  # funding cannot be drawn as shares of a whole

    # charts header bar, then the grid below it
    bar = max(after_value + 2, r + 2)
    book.style(s, bar, range(1, 10), bg_color=NAVY)
    book.put(s, bar, 1, "Charts / Kaaviot", bold=True, font_color=WHITE, font_size=11)
    ws.set_row(bar - 1, 22)
    total, gap = 625.0, 10.0

    def place(chart, x, y, w, h):
        chart.set_size({"width": pt_to_px(w), "height": pt_to_px(h)})
        ws.insert_chart(f"A{bar + 1}", chart,
                        {"x_offset": pt_to_px(x), "y_offset": pt_to_px(y), "object_position": 3})

    w3 = (total - 2 * gap) / 3
    pie_titles = [f"Assets FY{fy}", f"Funding FY{fy}", f"Where revenue went FY{fy}"]
    for i, slices in enumerate(pies):
        if slices is None:
            continue
        first, end = slices
        chart = book.wb.add_chart({"type": "pie"})
        chart.add_series({
            "categories": [s, first - 1, 7, end - 1, 7],
            "values": [s, first - 1, 8, end - 1, 8],
            "points": [{"fill": {"color": PALETTE[k % len(PALETTE)]},
                        "border": {"color": WHITE}} for k in range(end - first + 1)],
            "data_labels": {"percentage": True, "value": False,
                            "font": {"name": "Calibri", "size": 9, "bold": True,
                                     "color": WHITE}},
        })
        _chart_style(chart, pie_titles[i])
        place(chart, i * (w3 + gap), gap, w3, 230)

    n = len(data.years)
    y2, w2 = gap + 230 + gap, (total - gap) / 2
    bars = book.wb.add_chart({"type": "column"})
    for key, colour in (("revenue", NAVY), ("net_income", "#2A9D8F")):
        rr = book.rows[INCOME][key]
        bars.add_series({"name": [INCOME, rr - 1, 0], "categories": [INCOME, 3, 2, 3, 1 + n],
                         "values": [INCOME, rr - 1, 2, rr - 1, 1 + n],
                         "fill": {"color": colour}, "border": {"none": True}, "gap": 60})
    largest = max((abs(v) for v in data.values.get("revenue", {}).values()), default=0)
    billions = largest >= 10_000
    _chart_style(bars, f"Revenue and net income ({data.currency} {'bn' if billions else 'm'})")
    bars.set_y_axis(_axis({"display_units": "thousands", "display_units_visible": False,
                           "num_format": "0"} if billions else {"num_format": "#,##0"}))
    bars.set_x_axis(_axis(gridlines=False))
    place(bars, 0, y2, w2, 260)

    lines = book.wb.add_chart({"type": "line"})
    for key, colour in (("gross_margin", "#1F3A5F"), ("operating_margin", "#2E75B6"),
                        ("net_margin", "#2A9D8F"), ("equity_ratio", "#E9A23B")):
        _line_series(lines, RATIOS, book.rows[RATIOS][key], n, colour)
    _chart_style(lines, "Margins and equity ratio")
    lines.set_y_axis(_axis({"num_format": "0%"}))
    lines.set_x_axis(_axis(gridlines=False))
    lines.show_blanks_as("gap")
    place(lines, w2 + gap, y2, w2, 260)

    pe = book.wb.add_chart({"type": "line"})
    for key, colour in (("pe", "#1F3A5F"), ("ev_ebitda", "#E9A23B")):
        _line_series(pe, VALUATION, book.rows[VALUATION][key], n, colour)
    _chart_style(pe, "P/E and EV/EBITDA")
    pe.set_y_axis(_axis({"num_format": '0"x"'}))
    pe.set_x_axis(_axis(gridlines=False))
    pe.show_blanks_as("gap")
    place(pe, 0, y2 + 260 + gap, total, 240)

    # Last: the navy line under the subtitle across A2:I2, over any other border there.
    book.style(s, 2, range(1, 10), bottom=2, bottom_color=NAVY)


def _missing_inputs(book: Book, data: CompanyData, ctx: Ctx, price_key: str, fy: int) -> str:
    """A formula listing the inputs a blank valuation ratio lacks in this column, built
    from the cells themselves, so it follows prices typed into the workbook too."""
    m = book.rows[MARKET][price_key]
    price, ccy, converted = (f"'{MARKET}'!{c}{m}" for c in "CDH")
    when = "latest" if price_key == "latest" else "year-end"

    def blank(key):
        return f"COUNT({ctx.r(key)})<1"

    debt = data.debt.get(fy)
    no_debt = (debt.problem if debt else None) or "none tagged"
    if len(no_debt) > 180:  # Excel allows 255 characters of text in a formula
        no_debt = f"{no_debt[:177]}..."
    basic = data.get("eps_basic", fy)
    only_basic = f"; only basic EPS is tagged, {basic:.2f}" if basic is not None else ""
    eps, ebitda = ctx.r("eps_diluted"), ctx.r("ebitda")
    parts = [
        (f'IF(COUNT({price})<1,"; no {when} share price",'
        f'IF(COUNT({converted})<1,"; no FX rate for the "&{ccy}&" price",""))'),
        (f'IF({blank("eps_diluted")},"; no diluted EPS (P/E, earnings yield{only_basic})",'
        f'IF({eps}<=0,"; EPS ≤ 0 (P/E left blank)",""))'),
        (f'IF({blank("market_cap_shares")},"; no share count (market cap, EV, P/B, P/S, '
        f'yields)","")'),
        f'IF({blank("interest_bearing_debt")},"; no interest-bearing debt (net debt, EV): {no_debt}","")',
        f'IF({blank("cash")},"; no cash figure (net debt, EV)","")',
        (f'IF({blank("ebitda")},"; no EBITDA: "&IF({blank("operating_income")},'
        f'"operating income","depreciation and amortisation")&" not tagged in a known way (EV/EBITDA)",'
        f'IF({ebitda}<=0,"; EBITDA ≤ 0 (EV/EBITDA left blank)",""))'),
        f'IF({blank("dividends_per_share")},"; no dividend per share (dividend yield)","")',
        (f'IF({blank("equity_parent")},"; no equity of owners of parent (P/B)",'
         f'IF({ctx.r("equity_parent")}<=0,"; equity ≤ 0 (P/B left blank)",""))'),
        f'IF({blank("free_cash_flow")},"; no free cash flow (FCF yield)","")',
    ]
    return f"=MID({'&'.join(parts)},3,999)"


def export_company(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                   years: int = 10, prices_csv: Path | None = None,
                   missing: dict | None = None) -> Path:
    """Write the workbook. If `missing` is given, it receives {column: missing inputs}
    for each Valuation column with a blank input."""
    data = load_company(con, company.company_id, years)
    if not data.years:
        raise LookupError(f"No stored figures for {company.name}")
    prices = load_prices(prices_csv)
    unused = sorted(set(prices) - {str(fy) for fy in data.years} - {"latest"})
    if unused:
        log.warning("price file rows for %s ignored: the export covers %s-%s",
                    ", ".join(unused), data.years[0], data.years[-1])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    book = Book(path)
    book.year_cols = [xl_col_to_name(2 + j) for j in range(len(data.years))]

    # every statement row number must be known before any formula is written
    components = [(k, *COMPONENT_LABELS[k], "component") for k in DEBT_ITEMS
                  if k in data.values]
    at = [row[0] for row in BALANCE_ROWS].index("interest_bearing_debt") + 1
    adjustments = [(k, *NET_DEBT_LABELS[k], "component") for k in NET_DEBT_ITEMS
                   if k in data.values]
    balance_rows = [*BALANCE_ROWS[:at], *components, NET_DEBT_ROW, *adjustments,
                    ADJUSTED_NET_DEBT_ROW, *BALANCE_ROWS[at:]]
    for sheet, rows in ((INCOME, INCOME_ROWS), (BALANCE, balance_rows), (CASHFLOW, CASHFLOW_ROWS)):
        for i, (key, *_) in enumerate(rows):
            book.rows[sheet][key] = 5 + i
    _market_data(book, data, prices)  # its rows are needed by Valuation

    ccy = data.currency
    formulas = _statement_formulas(book, data)
    _statement(book, INCOME, INCOME_ROWS, data, formulas, f"{ccy} millions. Fiscal years in columns.")
    _statement(book, BALANCE, balance_rows, data, formulas,
               f"{ccy} millions. Fiscal years in columns. Interest-bearing debt is the sum of the "
               "components listed under it.")
    _statement(book, CASHFLOW, CASHFLOW_ROWS, data, formulas,
               f"{ccy} millions; outflows as positive numbers. Per-share figures in {ccy} and "
               "share counts as first reported in each year's own annual report.")

    def ctx(j: int, price_key: str | None = None) -> Ctx:
        price = f"'{MARKET}'!H{book.rows[MARKET][price_key]}" if price_key else None
        column = dict(zip(data.years, book.year_cols))
        fy = data.years[j]
        return Ctx(book, column[fy], column.get(fy - 1), column.get(fy - 5), price)

    _ratio_sheet(book, RATIOS, RATIO_LIST, "Ratios / Tunnusluvut",
                 "Every value is a formula: click a cell to see the calculation. Kaikki arvot "
                 "ovat kaavoja: klikkaa solua nähdäksesi laskutavan. Definitions on the "
                 "Ratio definitions sheet / kaavat Ratio definitions -välilehdellä.",
                 data.years, [ctx(j) for j in range(len(data.years))])
    for i, note in enumerate(data.restated):
        book.put(RATIOS, max(book.rows[RATIOS].values()) + 2 + i, 1, f"Note: {note}",
                 italic=True, font_color=GREY, font_size=9)
    latest = prices.get("latest", {})
    latest_label = (f"Latest ({latest['retrieved'].isoformat()})" if latest.get("retrieved")
                    else "Latest")
    contexts = [ctx(j, str(fy)) for j, fy in enumerate(data.years)]
    contexts.append(ctx(len(data.years) - 1, "latest"))
    _ratio_sheet(book, VALUATION, VALUATION_LIST, "Valuation / Arvostus",
                 "Live formulas from the statements and the Market data sheet. Blank = an input "
                 "is missing, usually the share price. Latest = latest price with the latest "
                 "fiscal year's figures.",
                 [*data.years, latest_label], contexts)
    gap_row = max(book.rows[VALUATION].values()) + 2
    book.rows[VALUATION]["missing_inputs"] = gap_row
    book.put(VALUATION, gap_row, 1, "Missing inputs (why a value is blank)", bold=True,
             valign="top")
    book.put(VALUATION, gap_row, 2, "Puuttuvat lähtötiedot", italic=True, font_color=GREY,
             valign="top")
    keys = [str(fy) for fy in data.years] + ["latest"]
    fys = [*data.years, data.years[-1]]
    for j, (ctx_j, key, fy) in enumerate(zip(contexts, keys, fys)):
        book.put(VALUATION, gap_row, 3 + j, _missing_inputs(book, data, ctx_j, key, fy),
                 text_wrap=True, valign="top", font_size=8, font_color="#9C2A00")
    book.ws[VALUATION].set_row(gap_row - 1, 120)

    _definitions(book)
    _sources(book, data)
    _summary(book, company, data, latest_col=xl_col_to_name(2 + len(data.years)))
    book.ws[SUMMARY].activate()
    if missing is not None:
        headers = [*map(str, data.years), "latest"]
        for j, header in enumerate(headers):
            text = book.value(VALUATION, gap_row, 3 + j)
            if isinstance(text, str) and text:
                missing[header] = text
    errors = book.close()
    if errors:
        raise RuntimeError(f"formula errors in the workbook: {errors[:5]}")
    return path
