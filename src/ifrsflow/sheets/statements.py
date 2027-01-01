from __future__ import annotations

from xlsxwriter.utility import xl_col_to_name

from ifrsflow.company_data import PER_SHARE_ITEMS, CompanyData
from ifrsflow.debt import DEBT_ITEMS
from ifrsflow.ltm import FULL_YEAR, LTM, MINUS, PLUS, QUARTER_DIVIDEND, YEARS_BACK
from ifrsflow.sheets.layout import header_row, row_lines, sheet_title, table_columns
from ifrsflow.tags import SECURITIES
from ifrsflow.workbook import (
    AMT,
    BALANCE,
    CASHFLOW,
    GREY,
    INCOME,
    LIGHT,
    MULT,
    NAVY,
    PER_SHARE,
    TWELVE,
    YEAR,
    Book,
)

# Each row is (item, English, Finnish, style)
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
COMPONENT_LABELS = {
    "debt_noncurrent": ("of which non-current borrowings", "josta pitkäaikaiset lainat"),
    "debt_current": ("of which current portion of long-term debt",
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
ADJUSTMENT_LABELS = {
    "pension_liability": ("Defined-benefit pension liabilities", "Eläkevelvoitteet"),
    "pension_asset": ("Defined-benefit pension assets", "Eläkesaamiset"),
}
NET_DEBT_ROW = ("net_debt", "Net debt", "Nettovelka", "total_light")
ADJUSTED_NET_DEBT_ROW = ("adjusted_net_debt", "Adjusted net debt", "Oikaistu nettovelka", "total")
CHART_LABEL = "chart_label"
BALANCE_ROWS = [
    ("cash", "Cash and cash equivalents", "Rahavarat", ""),
    ("securities_current", "Marketable securities, current", "Lyhytaikaiset arvopaperit", ""),
    ("marketable_shares", "Marketable shares, current", "Lyhytaikaiset osakesijoitukset", ""),
    ("other_short_term_investments", "Other short-term investments",
     "Muut lyhytaikaiset sijoitukset", ""),
    ("deposits", "Current deposits, loan receivables and investments",
     "Lyhytaikaiset talletukset, lainasaamiset ja sijoitukset", ""),
    ("inventories", "Inventories", "Vaihto-omaisuus", ""),
    ("current_assets", "Current assets", "Lyhytaikaiset varat", ""),
    ("total_assets", "Total assets", "Varat yhteensä (taseen loppusumma)", "total_light"),
    ("current_liabilities", "Current liabilities", "Lyhytaikainen vieras pääoma", ""),
    ("interest_bearing_debt", "Interest-bearing debt", "Korollinen vieras pääoma", ""),
    # the parts of the debt that the company reports come here
    ("total_liabilities", "Total liabilities", "Vieras pääoma yhteensä", "total"),
    ("temporary_equity", "Redeemable stock and minority interests",
     "Lunastettavat osakkeet ja määräysvallattomien osuudet", ""),
    ("equity_parent", "Equity, owners of parent", "Emoyhtiön omistajien oma pääoma", ""),
    ("preferred_stock", "of which preferred stock", "josta etuosakkeet", "component"),
    ("total_equity", "Total equity (incl. NCI)", "Oma pääoma yhteensä", "total"),
    ("total_liabilities_and_equity", "Total liabilities and equity", "Vastattavaa yhteensä",
     "total_light"),
]
IF_REPORTED = {*SECURITIES, "preferred_stock", "temporary_equity"}  # rows for the companies that have them
CASHFLOW_ROWS = [
    ("operating_cash_flow", "Operating cash flow", "Liiketoiminnan rahavirta", ""),
    ("capex", "Capital expenditure", "Investoinnit käyttöomaisuuteen", ""),
    ("free_cash_flow", "Free cash flow", "Vapaa kassavirta", "total_light"),
    ("dividends_paid", "Dividends paid", "Maksetut osingot", ""),
    ("share_buybacks", "Share buybacks", "Omien osakkeiden takaisinostot", ""),
    ("eps_diluted", "Diluted EPS", "Tulos/osake (laimennettu)", ""),
    ("dividends_per_share", "Dividend per share", "Osinko/osake", ""),
    (QUARTER_DIVIDEND, "Dividend per share, newest quarter", "", "component"),
    ("shares_diluted_avg", "Diluted shares (millions)", "Osakkeiden määrä, laimennettu (milj.)", ""),
    ("shares_outstanding", "Shares outstanding (millions)",
     "Ulkona olevat osakkeet (milj.)", ""),
    ("market_cap_shares", "Shares for market cap (millions)", "", "helper"),
    ("dividends_used", "Dividends for the ratios (see Sources)",
     "Tunnusluvuissa käytetyt osingot", "helper"),
    ("eps_next", "Diluted EPS as shown in next year's report", "", "helper"),
    ("split_step", "Share split before next year's report", "", "helper"),
    ("split_factor", "Share-split factor (today's shares per share then)", "", "helper"),
    (CHART_LABEL, "Period as written in the charts", "", "helper"),
]
# Rows that a bank or an insurer never has, and those it has only if one of the given items is reported
NEVER_FOR_BANKS = {"net_debt", "adjusted_net_debt", "free_cash_flow"}
SELDOM_FOR_BANKS = {
    "cost_of_revenue": ("cost_of_revenue", "gross_profit"),
    "gross_profit": ("cost_of_revenue", "gross_profit"),
    "operating_income": ("operating_income",), "ebitda": ("operating_income",),
    "inventories": ("inventories",), "capex": ("capex",),
    "current_assets": ("current_assets", "current_liabilities"),
    "current_liabilities": ("current_assets", "current_liabilities"),
}
FOLDED_ROWS = ("eps_next", "split_step", "split_factor", CHART_LABEL)  # one after another
OTHER_NAMES = {  # items that are only on the Sources sheet
    "eps_unfit": "Diluted EPS, not used",
    "depreciation_part": "Depreciation, a part only",
    "development_costs": "Development costs",
    "debt_drawn": "Short-term loans drawn − repaid",
    "lease_inside": "Leases inside the borrowings",
    "other_losses": "Losses outside operations",
    "net_debt_tagged": "Net debt as the company reports it",
    "eps_basic": "Basic EPS",
    "noncontrolling_interests": "Non-controlling interests",
    "shares_unused": "Shares outstanding, not used",
    "cost_unused": "Cost of purchases only",
    "cash_unused": "Cash with customers' money",
    "customer_payables": "Owed to customers",
    "dividend_in_year": "Dividend per share paid in the year",
    "financial_business": "Deposits or insurance",
    "other_income": "Other non-operating income",
    "nonoperating_income": "Non-operating income, total",
    "discontinued_income": "Income from discontinued operations",
    "preferred_dividends": "Preferred dividends",
    "intangibles_bought": "Purchase of intangible assets",
    "debt_principal": "Principal of the debt",
    "preferred_liquidation": "Preferred stock, liquidation value",
    "finance_lease_noncurrent": "Non-current finance leases",
    "finance_lease_current": "Current finance leases",
    "finance_lease_total": "Finance leases",
    "debt_other_tags": "Other tags for debt",
    "lease_room_noncurrent": "Non-current liabilities without a line",
    "lease_room_current": "Current liabilities without a line",
    "securities_unknown": "Current assets without a line",
}


# The items of the Sources sheet, named as on the other sheets
def item_names() -> dict[str, str]:
    names = {key: en for key, en, *_ in [*INCOME_ROWS, *BALANCE_ROWS, *CASHFLOW_ROWS]}
    names |= {key: en for key, (en, _) in {**COMPONENT_LABELS, **ADJUSTMENT_LABELS}.items()}
    for key, en in names.items():
        name = en.removeprefix("of which ").removesuffix(" (millions)")
        names[key] = name[0].upper() + name[1:]
    return names | OTHER_NAMES


def _suits_a_bank(data: CompanyData, key: str) -> bool:
    if key in SELDOM_FOR_BANKS:
        return any(data.values.get(item) for item in SELDOM_FOR_BANKS[key])
    return key not in NEVER_FOR_BANKS


# The rows of each statement, without those that would be empty for this company
def statement_rows(data: CompanyData) -> dict[str, list[tuple]]:
    debt = [(key, *COMPONENT_LABELS[key], "component") for key in DEBT_ITEMS
            if data.values.get(key)]
    adjustments = [(key, *labels, "component") for key, labels in ADJUSTMENT_LABELS.items()
                   if key in data.values]
    if adjustments:  # otherwise the row would only repeat net debt
        adjustments.append(ADJUSTED_NET_DEBT_ROW)
    after_debt = [row[0] for row in BALANCE_ROWS].index("interest_bearing_debt") + 1
    balance = [*BALANCE_ROWS[:after_debt], *debt, NET_DEBT_ROW, *adjustments,
               *BALANCE_ROWS[after_debt:]]
    balance = [row for row in balance
               if row[0] not in IF_REPORTED or any(data.values.get(row[0], {}).values())]

    left_out = set()
    if not data.get(QUARTER_DIVIDEND, data.newest):
        left_out.add(QUARTER_DIVIDEND)
    if not data.uneven_dividends:
        left_out.add("dividends_used")
    cashflow = [row for row in CASHFLOW_ROWS if row[0] not in left_out]
    rows = {INCOME: INCOME_ROWS, BALANCE: balance, CASHFLOW: cashflow}
    if data.financial:
        rows = {sheet: [row for row in shown if _suits_a_bank(data, row[0])]
                for sheet, shown in rows.items()}
    return rows


def write_statements(book: Book, data: CompanyData, statements: dict[str, list[tuple]]) -> None:
    ccy = data.currency
    columns = "Fiscal years in columns"
    if data.ltm:
        columns += ", then the last twelve months (LTM) and the same months in earlier years"
    subtitles = {
        INCOME: f"{ccy} millions. {columns}.",
        BALANCE: f"{ccy} millions. {columns}. Interest-bearing debt is the sum of the components "
                 "listed under it."
                 + (" Of a bank, an insurer or a broker it can be only a part, as the Sources sheet "
                    "says." if data.financial else ""),
        CASHFLOW: f"{ccy} millions; outflows as positive numbers. Per-share figures in {ccy} and "
                  "share counts as first reported in each year's own annual report. Helper rows "
                  "are folded: click +.",
    }
    formulas = _statement_formulas(book, data)
    for sheet, rows in statements.items():
        _statement(book, sheet, rows, data, formulas, subtitles[sheet])


def _statement(book: Book, sheet: str, rows: list[tuple], data: CompanyData, formulas: dict,
               subtitle: str) -> None:
    sheet_title(book, sheet, sheet, subtitle)
    header_row(book, sheet, 4, ["Item", "Suomeksi", *map(data.label, data.periods)])
    twelve = _twelve_columns(data)
    for key, en, fi, kind in rows:
        r = book.rows[sheet][key]
        total = kind.startswith("total")
        line = {"top": 1, "top_color": NAVY} if total else {}
        if kind == "total_light":
            line["bg_color"] = LIGHT
        minor = kind in ("component", "helper")
        muted = {"italic": True, "font_color": GREY} if minor else {}
        indent = {"indent": 1} if minor else {}
        book.put(sheet, r, 1, en, bold=total, **line, **muted, **indent)
        book.put(sheet, r, 2, fi, italic=True, font_color=GREY, **line, **indent)
        style = {"num_format": _number_format(key), "align": "right", "bold": total, **line, **muted}
        for j, period in enumerate(data.periods):
            c = 3 + j
            if key in formulas and (formula := formulas[key](j)):
                book.guarded(sheet, r, c, *formula, **style)
            elif key == CHART_LABEL:  # "LTM 10/2026" would tilt all labels of the axis
                book.put(sheet, r, c, LTM if period == LTM else data.label(period), **style)
            elif period in twelve and key in book.rows[TWELVE]:
                source = book.ref(key, twelve[period], TWELVE)
                book.guarded(sheet, r, c, source, [source], **style)
            else:
                book.put(sheet, r, c, data.get(key, period), **style)
    row_lines(book, sheet, 5, 4 + len(rows), 2 + len(data.periods))
    if sheet == CASHFLOW:
        folded = [book.rows[sheet][key] for key in FOLDED_ROWS]
        for r in folded:
            book.ws[sheet].set_row(r - 1, 18, None, {"level": 1, "hidden": True})
        book.ws[sheet].set_row(folded[-1], 18, None, {"collapsed": True})  # has the + button
    table_columns(book, sheet, 2, len(data.periods))


def _number_format(key: str) -> str:
    if key in PER_SHARE_ITEMS:
        return PER_SHARE
    if key.startswith("split_"):
        return MULT
    return YEAR if key == CHART_LABEL else AMT


# Each function takes the index of a column and gives (formula, cells it needs), or None when the
# company reports the figure itself
def _statement_formulas(book: Book, data: CompanyData) -> dict:
    cols = book.year_cols

    def r(key, j):
        return book.ref(key, cols[j])

    def gross_profit(j):
        if data.periods[j] in data.values.get("gross_profit", {}):
            return None
        if not data.us_gaap:
            # IFRS companies with a real gross profit report it. Equinor's "cost of sales" is only
            # what it buys to sell, and its other costs are on separate lines.
            return '""', []
        revenue, cost = r("revenue", j), r("cost_of_revenue", j)
        return f"{revenue}-{cost}", [revenue, cost]

    def ebitda(j):
        operating, depreciation = r("operating_income", j), r("depreciation_amortization", j)
        return f"{operating}+{depreciation}", [operating, depreciation]

    def interest_bearing_debt(j):
        components = [r(k, j) for k in DEBT_ITEMS if k in book.rows[BALANCE]]
        if not components:
            return '""', []
        refs = f"{components[0]}:{components[-1].split('!')[1]}"  # the rows are next to each other
        return f'IF(COUNT({refs})=0,"",SUM({refs}))', []

    # Current securities and deposits count as cash
    def net_debt(j):
        if data.financial or data.periods[j] in data.unknown_securities:
            return '""', []
        debt, cash = r("interest_bearing_debt", j), r("cash", j)
        securities = [f"-N({r(key, j)})" for key in SECURITIES if key in book.rows[BALANCE]]
        return f"{debt}-{cash}{''.join(securities)}", [debt, cash]

    def adjusted_net_debt(j):
        expr, rows = r("net_debt", j), book.rows[BALANCE]
        if "pension_liability" in rows:  # a surplus is not cash
            asset = f"-N({r('pension_asset', j)})" if "pension_asset" in rows else ""
            expr += f"+MAX(0,N({r('pension_liability', j)}){asset})"
        return expr, [r("net_debt", j)]

    def shares_diluted_avg(j):
        if data.periods[j] in data.values.get("shares_diluted_avg", {}):
            return None
        income, eps = r("net_income", j), r("eps_diluted", j)
        return f"{income}/{eps}", [income, eps]

    def dividends_used(j):
        if data.periods[j] != LTM:
            return r("dividends_paid", j), [r("dividends_paid", j)]
        dps, shares = r("dividends_per_share", j), r("shares_diluted_avg", j)
        return f"{dps}*{shares}", [dps, shares]

    def total_liabilities(j):
        if data.periods[j] in data.values.get("total_liabilities", {}):
            return None
        both, equity = r("total_liabilities_and_equity", j), r("total_equity", j)
        redeemable = ""  # neither debt nor equity
        if "temporary_equity" in book.rows[BALANCE]:
            redeemable = f"-N({r('temporary_equity', j)})"
        return f"{both}-{equity}{redeemable}", [both, equity]

    def split_factor(j):
        if data.periods[j] in YEARS_BACK:  # already on the newest report's share basis
            return "1", []
        step = r("split_step", j)
        return (step if j == len(data.years) - 1 else f"{step}*{r('split_factor', j + 1)}"), []

    def market_cap_shares(j):
        if data.periods[j] in data.shares_unclear:
            return '""', []
        outstanding, average = r("shares_outstanding", j), r("shares_diluted_avg", j)
        return f"IF(COUNT({outstanding})=1,{outstanding},{average})", []

    def free_cash_flow(j):
        operating, capex = r("operating_cash_flow", j), r("capex", j)
        return '""' if data.financial else f"{operating}-{capex}", [operating, capex]

    return {
        "gross_profit": gross_profit,
        "ebitda": ebitda,
        "interest_bearing_debt": interest_bearing_debt,
        "net_debt": net_debt,
        "adjusted_net_debt": adjusted_net_debt,
        "total_liabilities": total_liabilities,
        "shares_diluted_avg": shares_diluted_avg,
        "dividends_used": dividends_used,
        "market_cap_shares": market_cap_shares,
        "free_cash_flow": free_cash_flow,
        "split_factor": split_factor,
    }


# The column of each period's result, after its three parts
def _twelve_columns(data: CompanyData) -> dict[str, str]:
    periods = [p for p in YEARS_BACK if p in data.year_end]
    return {p: xl_col_to_name(4 * i) for i, p in enumerate(periods, start=1)}


def split_name(split: float) -> str:
    return f"{split:g}-for-1" if split > 1 else f"1-for-{1 / split:g}"


def write_twelve_months(book: Book, data: CompanyData, statements: dict[str, list[tuple]]) -> None:
    s, last, names = TWELVE, data.years[-1], item_names()
    periods = list(_twelve_columns(data))
    headers = []
    for period in periods:
        end, back = data.year_end[period], YEARS_BACK[period]
        # a company's quarters can end on another date each year: Coca-Cola's in September or October
        minus = data.ltm_ends.get((period, MINUS)) or end.replace(year=end.year - 1, day=1)
        headers += [f"FY{last - back}", f"− to {minus.month}/{minus.year}",
                    f"+ to {end.month}/{end.year}", data.label(period)]
    split = (f" Per-share figures are shown after the {split_name(data.ltm_split)} share split."
             if data.ltm_split not in (None, 1) else "")
    sheet_title(book, s, "Last 12 months",
                f"{data.currency} millions. Full year − same months of last year + this year so far. "
                f"Balance sheet and share counts are the newest ones. Newest report: "
                f"{data.newest_report}.{split}")
    header_row(book, s, 4, ["Item", *headers], numeric_from=2)
    ncols = 1 + len(headers)
    r = 5
    for title, rows in statements.items():
        shown = [row for row in rows if any(p in data.values.get(row[0], {}) for p in periods)]
        if not shown:
            continue
        book.style(s, r, range(1, ncols + 1), bg_color=LIGHT)
        book.put(s, r, 1, title, bold=True, font_color=NAVY)
        for key, en, *_ in shown:
            r += 1
            book.rows[s][key] = r
            fmt = PER_SHARE if key in PER_SHARE_ITEMS else AMT
            # the total, which "of which" would refer to, is only on the Balance sheet
            book.put(s, r, 1, names[key] if key in DEBT_ITEMS else en, indent=1)
            for period, first in zip(periods, range(2, ncols, 4)):
                parts, result = data.ltm.get((period, key), {}), first + 3
                style = {"num_format": fmt, "align": "right"}
                for c, part in enumerate((FULL_YEAR, MINUS, PLUS), start=first):
                    book.put(s, r, c, parts.get(part), font_color=GREY, **style)
                if PLUS in parts:
                    a, b, c = (f"{xl_col_to_name(first - 1 + i)}{r}" for i in range(3))
                    book.guarded(s, r, result, f"{a}-{b}+{c}", [a, b, c], bold=True, **style)
                else:
                    book.put(s, r, result, data.get(key, period), bold=True, **style)
        r += 1
    row_lines(book, s, 5, r - 1, ncols)
    table_columns(book, s, 1, len(headers), width=74)
