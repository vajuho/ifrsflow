from __future__ import annotations

from collections import defaultdict

from ifrsflow.company_data import CompanyData
from ifrsflow.ltm import LTM, OLD, note_name
from ifrsflow.ratios import Ctx
from ifrsflow.sheets.layout import is_number
from ifrsflow.sheets.market import split_doubt
from ifrsflow.sheets.statements import FOLDED_ROWS
from ifrsflow.workbook import CASHFLOW, GREY, MARKET, RATIOS, SUMMARY, Book

MISSING_INPUTS = "Missing inputs (why a value is blank)"


# A part of a formula: the text if the condition is true. The parts are joined with "&", and the
# first "; " is cut off. Excel allows 255 characters of text in one piece.
def reason(condition: str, text: str, otherwise: str = '""') -> str:
    if len(text) > 250:
        text = f"{text[:247]}..."
    return f'IF({condition},"; {text}",{otherwise})'


def _blank(ctx: Ctx, *keys: str) -> str:
    return f"COUNT({','.join(ctx.r(key) for key in keys)})<{len(keys)}"


# Why the last twelve months lack a figure. It is in a note for the Sources sheet:
# "LTM 9/2026: Revenue is blank: no report shows it for the same months of last year."
def _ltm_problem(data: CompanyData, key: str, name: str) -> str | None:
    start = f"{data.label(LTM)}: {note_name(key)} is blank: "
    found = next((note for note in data.notes if note.startswith(start)), None)
    if not found:
        return None
    why = found.removeprefix(start).rstrip(".").removesuffix(", so they cannot be combined")
    return why.replace(" it ", f" {name} ")


def _no_figure(data: CompanyData, key: str, name: str, period: int | str) -> str:
    if why := data.why_refused(key, period):
        return f"{name} {why}"
    if period == LTM:
        if problem := _ltm_problem(data, key, name):
            return problem
        if any(data.get(key, year) is not None for year in data.years):
            return f"{name} for the last 12 months is not known"
    return f"the program could not read {name} from the report"


def _no_free_cash_flow(data: CompanyData, period: int | str) -> str:
    for key, name in (("operating_cash_flow", "operating cash flow"),
                      ("capex", "capital expenditure")):
        if data.get(key, period) is None:
            return _no_figure(data, key, name, period)
    return "free cash flow is not known"


def _no_debt(data: CompanyData, period: int | str) -> str:
    if debt := data.debt.get(period):
        return debt.problem.split(". ")[0] if debt.problem else "the total debt is not clear from the reports"
    return "the program found no loans in the report, and if there are none, net debt is minus the cash"


def _no_dividend(data: CompanyData, period: int | str) -> str:
    year = data.years[-1] if period == LTM else period
    if why := (data.why_refused("dividends_per_share", period)
               or data.why_refused("dividends_per_share", year)):
        return f"dividend per share {why}"
    if data.no_dividend(period):
        return "no dividend"
    if data.get("dividends_paid", period):
        return "dividends are paid, but the program could not read the amount per share"
    return _no_figure(data, "dividends_per_share", "dividend per share", period)


def no_growth(data: CompanyData) -> str:
    now = data.get("eps_diluted", data.newest)
    then = data.get("eps_diluted", OLD if data.ltm else data.years[-1] - 5)
    if now is None:
        return _no_figure(data, "eps_diluted", "diluted EPS", data.newest)
    if now <= 0:
        return "the company makes no profit"
    if then is None and (why := data.why_refused("eps_diluted", data.years[-1] - 5)):
        return f"diluted EPS from 5 years ago {why}"
    if then is None:
        return "no EPS for the same months 5 years ago" if data.ltm else "no EPS from 5 years ago"
    return "it made no profit 5 years ago"


# The figures of the Summary, and what they are calculated from
NEEDS = {
    "net income": ["net_income"], "net margin": ["revenue", "net_income"],
    "EBITDA": ["operating_income", "depreciation_amortization"],
    "EV/EBITDA": ["operating_income", "depreciation_amortization"], "P/E": ["eps_diluted"],
    "market cap": ["market_cap_shares"], "EV": ["market_cap_shares", "interest_bearing_debt", "cash"],
    "P/B": ["market_cap_shares", "equity_parent"], "FCF yield": ["market_cap_shares", "free_cash_flow"],
    "net gearing": ["interest_bearing_debt", "cash"], "ROE": ["net_income", "equity_parent"],
    "ROI": ["interest_bearing_debt", "interest_expense", "pretax_income"],
    "current ratio": ["current_assets", "current_liabilities"],
    "quick ratio": ["current_assets", "current_liabilities", "inventories"],
}
NEED_A_PRICE = {"EV/EBITDA", "P/E", "market cap", "EV", "P/B", "FCF yield"}
FOR_BANKS = {"net income", "ROE", "market cap", "P/E", "P/B"}
NAMES = {
    "revenue": "revenue", "net_income": "net income", "operating_income": "operating income",
    "depreciation_amortization": "depreciation", "equity_parent": "equity",
    "interest_expense": "interest expense", "pretax_income": "profit before tax", "cash": "cash",
    "current_assets": "the total of current assets",
    "current_liabilities": "the total of current liabilities",
    "inventories": "inventory", "eps_diluted": "diluted EPS",
}


def _why_blank(data: CompanyData, key: str) -> str:
    period = data.newest
    if key == "market_cap_shares":
        return "the program could not read the share count from the report"
    if key == "interest_bearing_debt":
        return _no_debt(data, period)
    if key == "free_cash_flow":
        return _no_free_cash_flow(data, period)
    if key == "eps_diluted" and (basic := data.get("eps_basic", period)) is not None:
        return f"only basic EPS, {basic:.2f}, is in the data"
    return _no_figure(data, key, NAMES[key], period)


# The Summary's note about its blank cells: the first missing input of each, and the figures with the
# same reason together. The cells tell about losses themselves, and the price has its own note.
def blank_because(book: Book, data: CompanyData, ctx: Ctx, has_price: bool) -> str:
    needs = {figure: keys for figure, keys in NEEDS.items()
             if (has_price or figure not in NEED_A_PRICE)
             and (figure in FOR_BANKS or not data.financial)}
    if not data.financial:
        needs = {f"revenue {data.period_name(data.newest)}": ["revenue"], **needs}
    figures, inputs = defaultdict(list), defaultdict(list)
    for figure, keys in needs.items():
        missing = [key for key in keys if book.result(f"={_blank(ctx, key)}", SUMMARY)]
        if missing:
            why = _why_blank(data, missing[0])
            figures[why].append(figure)
            inputs[why].append(missing[0])

    parts = []
    if has_price and (doubt := split_doubt(book, data)):
        parts.append(reason(*doubt))
    parts += [reason(_blank(ctx, *dict.fromkeys(inputs[why])), f"{why} ({', '.join(figures[why])})")
              for why in figures]
    if data.newest in data.unknown_securities:
        parts.append(reason("TRUE", "the amount of current securities is not known "
                            f"({'EV, ' if has_price else ''}net gearing)"))
    if has_price and not data.no_dividend(data.newest):
        parts.append(reason(_blank(ctx, "dividends_per_share"),
                            f"{_no_dividend(data, data.newest)} (dividend yield)"))
    if not parts:
        return ""
    reasons = f"MID({'&'.join(parts)},3,999)"
    return f'=IF({reasons}="","","Blank because: "&{reasons}&".")'


# A formula that lists what the ratios of one Valuation column lack. It looks at the cells, so it
# follows prices typed into the workbook.
def missing_inputs(book: Book, data: CompanyData, ctx: Ctx, price_key: str,
                   period: int | str) -> str:
    row, latest = book.rows[MARKET][price_key], price_key == "latest"
    price, currency, converted = (f"'{MARKET}'!{col}{row}" for col in "CDH")
    no_rate = reason(f"COUNT({converted})<1", f'no FX rate for the "&{currency}&" price')
    if latest and (doubt := split_doubt(book, data)):
        no_rate = reason(*doubt, no_rate)
    basic = data.get("eps_basic", period)
    only_basic = f"; only basic EPS is in the data, {basic:.2f}" if basic is not None else ""
    refused = data.why_refused("eps_diluted", period)
    no_eps = f"diluted EPS {refused}" if refused else "no diluted EPS"
    no_count = (" at the year end, and the average changed by over 20%"
                if period in data.shares_unclear else "")
    parts = [
        reason(f"COUNT({price})<1", f"no {'latest' if latest else 'year-end'} share price", no_rate),
        reason(_blank(ctx, "eps_diluted"), f"{no_eps} (P/E, earnings yield{only_basic})",
               reason(f"{ctx.r('eps_diluted')}<=0", "EPS ≤ 0 (P/E left blank)")),
        reason(_blank(ctx, "market_cap_shares"),
               f"no share count{no_count} (market cap, EV, P/B, P/S, yields)"),
        reason(_blank(ctx, "revenue"), f"{_no_figure(data, 'revenue', 'revenue', period)} "
                                       f"({'P/S' if data.financial else 'P/S, EV/Sales'})")]
    if not data.financial:
        parts += _business_gaps(data, ctx, period)
    parts += [
        reason(_blank(ctx, "dividends_per_share"), f"{_no_dividend(data, period)} (dividend yield)"),
        reason(_blank(ctx, "equity_parent"), "no equity of owners of parent (P/B)",
               reason(f"{ctx.common_equity()}<=0", "equity ≤ 0 (P/B left blank)"))]
    if not data.financial:
        parts.append(reason(_blank(ctx, "free_cash_flow"), f"{_no_free_cash_flow(data, period)} "
                                                           "(FCF yield, cash conversion)"))
    if latest and not data.financial:
        parts.append(reason(_blank(ctx, "current_assets", "current_liabilities"),
                            "no current assets or liabilities (current and quick ratio)",
                            reason(_blank(ctx, "inventories"), "no inventories (quick ratio)")))
    if ctx.buybacks_unknown:
        parts.append(reason(_blank(ctx, "share_buybacks"),
                            "buybacks could not be calculated (shareholder yield)"))
    return f"=MID({'&'.join(parts)},3,999)"


def _business_gaps(data: CompanyData, ctx: Ctx, period: int | str) -> list[str]:
    def missing(key: str, name: str, ratios: str, otherwise: str = '""') -> str:
        text = f"{_no_figure(data, key, name, period)} ({ratios})"
        return reason(_blank(ctx, key), text, otherwise)

    debt = data.debt.get(period)
    problem = (debt.problem if debt else None) or "the program found none in the report"
    parts = [reason(_blank(ctx, "interest_bearing_debt"),
                    f"no interest-bearing debt (net debt, EV, ROI): {problem}"),
             reason(_blank(ctx, "cash"), "no cash figure (net debt, EV)")]
    if period in data.unknown_securities:
        parts.append('"; the amount of current securities is not known (net debt, EV)"')
    negative = reason(f"{ctx.r('ebitda')}<=0", "EBITDA ≤ 0 (EV/EBITDA left blank)")
    no_depreciation = missing("depreciation_amortization", "depreciation", "EBITDA, EV/EBITDA",
                              negative)
    parts += [missing("operating_income", "operating income",
                      "EBITDA, EV/EBITDA, EV/EBIT, operating margin, interest coverage",
                      no_depreciation),
              missing("interest_expense", "interest expense", "ROI, interest coverage")]
    return parts


def _why_blank_row(data: CompanyData, sheet: str, key: str) -> str:
    if sheet == RATIOS:
        return "an input is missing, see the statements"
    if key in data.left_blank or any(item == key for item, _ in data.refused) or (key == "ebitda" and "operating_income" in data.left_blank):
        return "left blank on purpose, see the Sources sheet"
    return "the reports have no figure that the program can use"


def name_blank_rows(book: Book, sheet: str, data: CompanyData) -> None:
    columns = range(3, 3 + len(data.periods))
    rows = {key: r for key, r in book.rows[sheet].items()
            if sheet != CASHFLOW or key not in FOLDED_ROWS}
    names = defaultdict(list)
    for key, r in rows.items():
        if not any(is_number(book.value(sheet, r, c)) for c in columns):
            names[_why_blank_row(data, sheet, key)].append(book.value(sheet, r, 1))
    last = max(r for s, r, _ in book.cells if s == sheet)
    gap = 1 if last > max(book.rows[sheet].values()) else 2  # there are notes already
    for r, (why, blank) in enumerate(names.items(), start=last + gap):
        book.put(sheet, r, 1, f"Blank in every column ({why}): {', '.join(blank)}.",
                 italic=True, font_color=GREY, font_size=9)
