from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from statistics import median
from typing import NamedTuple

import duckdb

from ifrsflow.debt import (
    DEBT_ITEMS,
    INCOMPLETE,
    LEASE_ITEMS,
    ROUNDING,
    Debt,
    choose,
    drop_partial_years,
    evaluate,
)
from ifrsflow.ltm import (
    FULL_YEAR,
    LTM,
    MINUS,
    NEWEST,
    PLUS,
    QUARTER_DIVIDEND,
    SPLIT_RATIOS,
    YEAR_END,
    YEARS_BACK,
    split_step,
)
from ifrsflow.tags import (
    ALL_DEPRECIATION,
    BALANCE_SHEET_COUNT,
    BANK_REVENUE,
    CAPEX_WITH_EXPLORATION,
    CAPEX_WITH_INTANGIBLES,
    COMPANY_DEBT,
    CORRECTED_UNIT,
    CUSTOMER_DEPOSITS,
    HELPER_ITEMS,
    ISSUED_COUNT,
    PAID_IN_YEAR,
    PAID_TO_ALL,
    RESTRICTED_CASH,
    SECURITIES,
    TRUST_COUNT,
    UNUSED_COUNT,
)
from ifrsflow.validate import UNEVEN_EPS, find_doubts, implausible_dividend, wrong_scale

PER_SHARE_ITEMS = {"eps_diluted", "eps_basic", "dividends_per_share", "eps_next",
                   "dividend_in_year", QUARTER_DIVIDEND}
FIRST_REPORTED = {"eps_diluted", "eps_basic", "dividends_per_share", "shares_diluted_avg"}
COSTS = {"cost_of_revenue": "Cost of revenue", "interest_expense": "Interest expense",
         "depreciation_amortization": "Depreciation and amortisation", "capex": "Capital expenditure",
         "dividends_paid": "Dividends paid", "share_buybacks": "Share buybacks"}
# Figures for which a later correction by the company is noted
RESTATABLE = {"revenue": "Revenue", "cost_of_revenue": "Cost of revenue",
              "gross_profit": "Gross profit", "operating_income": "Operating income",
              "pretax_income": "Profit before tax", "net_income": "Net income",
              "operating_cash_flow": "Operating cash flow", "total_assets": "Total assets",
              "total_equity": "Total equity"}
CORRECTED = {"eps_diluted": "Diluted EPS", "eps_basic": "Basic EPS",
             "dividends_per_share": "Dividend per share"}
SCALED = {"revenue": "Revenue", "total_assets": "Total assets", "total_equity": "Total equity",
          "shares_diluted_avg": "Average shares", "shares_outstanding": "Shares outstanding"}
TOO_LOW = "is not shown: the tagged one is clearly less than what was paid"
WRONG_EPS = 0.5  # difference from net income / shares
RESTATED = 0.02  # smaller changes are not mentioned
UNEVEN_DIVIDENDS = 0.10  # dividends paid / (dividend per share x shares) - 1
UNTAGGED_DIVIDENDS = 1.15  # dividends paid / (dividend per share x shares)
QUARTER_ONLY = 2.0  # the same for a company with preferred stock
FINAL_ONLY, CLOSE_TO_PAID, SURELY_PART = 0.85, 0.95, 0.75  # dividend / what is paid in a year
USUAL_INTEREST = 0.05  # of the debt, where no interest is tagged
UNEXPLAINED = 0.10  # share of the operating income
HIGH_PREFERRED_YIELD = 0.1
LARGE_PART = 0.1  # of total assets, owed to customers: a bank or a broker
DEPOSITS = (CUSTOMER_DEPOSITS, "ifrs-full:DepositsFromCustomers")
SMALL_PREFERRED = 0.02  # share of the equity
SHARES_CHANGED = 1.2  # average count / the year before's


# One reported figure and where it comes from
class Figure(NamedTuple):
    period: int | str  # a fiscal year, or LTM, PRIOR or OLD
    period_end: date
    item: str
    value: float
    unit: str
    tag: str
    filing_id: str
    form: str
    filed: date


@dataclass
class CompanyData:
    years: list[int]
    values: dict[str, dict[int | str, float]]  # item -> period -> value in display units
    year_end: dict[int | str, date]
    currency: str
    sources: list[Figure]
    notes: list[str] = field(default_factory=list)
    debt: dict[int | str, Debt] = field(default_factory=dict)
    us_gaap: bool = False
    # A bank or an insurer: it tags deposits of customers or insurance liabilities, and no current
    # assets or liabilities. Debt and cash are then its business, so net debt, EV, free cash flow
    # and what is calculated from them are left blank.
    financial: bool = False
    finance_costs: bool = False  # the newest interest expense is all finance costs, see the note
    restated_profits: list[int] = field(default_factory=list)  # fiscal years
    restated: list[str] = field(default_factory=list)  # also shown on the Ratios sheet
    # later change of revenue by fiscal year, for years where it breaks the 5-year comparison
    revenue_breaks: dict[int, float] = field(default_factory=dict)
    # periods that may have current securities of an unknown amount -> current assets without a line
    unknown_securities: dict[int | str, float] = field(default_factory=dict)
    # fiscal years with only an average share count, although the count changed a lot
    shares_unclear: list[int] = field(default_factory=list)
    left_blank: dict[str, str] = field(default_factory=dict)  # item -> what is wrong with it
    # the same for one period only: (item, period) -> what is wrong
    refused: dict[tuple[str, int | str], str] = field(default_factory=dict)
    doubts: list[str] = field(default_factory=list)  # figures that do not fit each other
    whole_dividends: list[int] = field(default_factory=list)  # that replaced a part of the dividend
    preferred_unknown: bool = False  # preferred dividends are paid, but no preferred stock is tagged
    uneven_dividends: bool = False  # the ratios use dividend per share × shares, see the note
    buybacks_unknown: bool = False  # of the last twelve months, although there may be some
    # (LTM, PRIOR or OLD, item) -> part -> value in display units, on today's share basis
    ltm: dict[tuple[str, str], dict[str, float]] = field(default_factory=dict)
    # (LTM, PRIOR or OLD, MINUS or PLUS) -> the last day of those months
    ltm_ends: dict[tuple[str, str], date] = field(default_factory=dict)
    # a share split between the last annual report and the newest one; None if unclear
    ltm_split: float | None = 1.0
    ltm_problem: str | None = None  # why a newer interim report is not used
    interim_read: bool = False      # the source has interim reports and they were looked at
    may_have_adrs: bool = False     # a foreign company at the SEC, with a 20-F report
    has_interim: bool = False       # the source has interim reports (or may have: not read yet)
    newest_report: str = ""         # e.g. "10-Q filed 2026-12-09"
    newest_filed: date | None = None
    newer_report: str | None = None  # one whose figures are not in the data yet
    reports_on: date | None = None  # when the reports were last downloaded

    def get(self, item: str, period: int | str) -> float | None:
        return self.values.get(item, {}).get(period)

    def set(self, item: str, period: int | str, value: float) -> None:
        self.values.setdefault(item, {})[period] = value

    # Leaves out a figure that the reports have, and returns it
    def refuse(self, item: str, period: int | str, why: str) -> float | None:
        self.refused[item, period] = why
        return self.values.get(item, {}).pop(period, None)

    # Why a figure that the reports have is not shown
    def why_refused(self, item: str, period: int | str) -> str | None:
        return self.refused.get((item, period)) or self.left_blank.get(item)

    # The columns of the statements: the fiscal years, then the last twelve months and the same
    # months one and five years earlier
    @property
    def periods(self) -> list:
        return [*self.years, *(p for p in YEARS_BACK if p in self.year_end)]

    @property
    def newest(self) -> int | str:
        return LTM if self.ltm else self.years[-1]

    # Text for "pays no dividend". None if one is paid, or if only the amount per share is missing
    def no_dividend(self, period: int | str) -> str | None:
        items = [self.values.get(item, {}) for item in ("dividends_per_share", "dividends_paid")]
        if any(by_period.get(period) for by_period in items):
            return None
        if not any(value for by_period in items for value in by_period.values()):
            return "none reported"
        earlier = [] if isinstance(period, str) and period != LTM else [
            fy for fy in reversed(self.years) if period == LTM or fy < period]
        for p in (period, *earlier):  # the last one that is known
            known = [by_period[p] for by_period in items if p in by_period]
            if known:
                return None if any(known) else f"none paid in {self.period_name(p)}"
        return None

    # The heading of a column: 2026, or "LTM 10/2026"
    def label(self, period: int | str) -> int | str:
        if isinstance(period, int):
            return period
        end = self.year_end[period]
        return f"LTM {end.month}/{end.year}"

    # The same in a text: FY2026, or "LTM 10/2026"
    def period_name(self, period: int | str) -> str:
        return f"FY{period}" if isinstance(period, int) else str(self.label(period))


# Amounts and share counts in millions, per-share figures as they are
def _display(item: str, value: float) -> float:
    return value if item in PER_SHARE_ITEMS else value / 1e6 + 0.0  # -0.0 -> 0.0


# EUR and EUR/shares -> EUR
def _currency(unit: str) -> str | None:
    return None if unit == "shares" else unit.split("/")[0]


# The columns of the database that make a Figure
_COLUMNS = "fiscal_year, period_end, item, value, unit, source_tag, filing_id, form, filed_date"
Figures = dict[tuple[int | str, str], Figure]  # by period and item


# The latest figures of each year. Per-share figures and the diluted share count are the first
# reported ones, so that they match the share price of that time.
def load_company(con: duckdb.DuckDBPyConnection, company_id: str, years: int) -> CompanyData:
    latest = [Figure(*row) for row in con.execute(
        f"SELECT {_COLUMNS} FROM financials_latest WHERE company_id = ? "
        "ORDER BY fiscal_year, period_end", [company_id]).fetchall()]
    year_end: dict[int, date] = {}
    currency_of: dict[int, str] = {}
    for x in latest:
        if "/" not in x.unit and x.unit != "shares":  # money items define the fiscal years
            year_end[x.period] = max(year_end.get(x.period, x.period_end), x.period_end)
            if x.item in ("total_assets", "revenue") or x.period not in currency_of:
                currency_of[x.period] = x.unit
    currency = currency_of[max(year_end)] if year_end else ""
    kept = [fy for fy in sorted(year_end) if currency_of[fy] == currency][-years:]
    data = CompanyData(kept, {}, year_end, currency, [])
    if not kept:
        return data

    figures: Figures = {}
    latest = [x for x in latest if x.item not in FIRST_REPORTED and x.item not in DEBT_ITEMS]
    first, late_eps = _first_reported(con, company_id)
    for x in [*latest, *first, *_next_reports(con, company_id)]:
        if x.period in kept and _currency(x.unit) in (None, currency):
            figures[x.period, x.item] = x  # a later one replaces an earlier one
            data.set(x.item, x.period, _display(x.item, x.value))
    other_currency = sorted(fy for fy in year_end if currency_of[fy] != currency)
    if other_currency:
        data.notes.append(
            f"The company reported in another currency in {_list(other_currency)}; those years "
            f"are left out, because amounts are not converted to {currency}.")
    debt_figures = _load_debt(con, company_id, data)
    ltm_figures, ltm_sources = _load_ltm(con, company_id, data)
    sources = [x for _, x in sorted({**figures, **debt_figures}.items())] + ltm_sources
    data.sources = [x for x in sources if x.item not in HELPER_ITEMS or x.item == COMPANY_DEBT]
    # by most of the figures: ING has one tag of the other kind
    tags = [x.tag.split(":")[0] for x in figures.values()]
    data.us_gaap = tags.count("us-gaap") > tags.count("ifrs-full")
    _restatements(con, company_id, data, figures)
    newest_year = [x for x in figures.values() if x.period == kept[-1]]
    if data.ltm:
        newest = max(x for x in ltm_sources if x.period == LTM and x.item == "total_assets")
        data.newest_report, data.newest_filed = f"{newest.form} filed {newest.filed}", newest.filed
    else:
        data.newest_filed = max(x.filed for x in newest_year)
        data.newest_report = f"{newest_year[0].form} filed {data.newest_filed}"

    data.may_have_adrs = any(x.form.startswith("20-F") for x in newest_year)
    figures |= ltm_figures
    _fill_equity(data, figures)
    _check_equity(data)
    _check_values(data)
    _check_scale(data)
    _check_eps(data)
    _check_late_eps(data, late_eps)
    _check_operating_income(data)
    _check_against_revenue(data)
    _check_debt(data)
    _check_preferred_stock(data)
    _check_dividend_per_share(data, figures)
    _check_dividends(data)
    _check_business(data, figures)
    _check_securities(data)
    # not of a figure that is left blank, or of a bank's cash flow
    unused = {"operating_cash_flow"} if data.financial else set()
    names = tuple(f"{label} was " for item, label in RESTATABLE.items()
                  if item in unused or not data.values.get(item))
    data.restated = [note for note in data.restated if not note.startswith(names)]
    data.notes += data.restated
    data.doubts = find_doubts(data)
    data.values["split_step"] = _split_steps(con, company_id, data)
    _check_year_end_shares(data)
    _note_sources(data, figures)
    _note_share_counts(data, figures)
    _note_calculated(data, figures)
    return data


# Also returns the years whose own report has figures, but no diluted EPS
def _first_reported(con, company_id: str) -> tuple[list[Figure], set[int]]:
    rows = con.execute(
        f"SELECT {_COLUMNS}, is_comparative FROM financials_versions WHERE company_id = ? "
        "AND list_contains(?, item)", [company_id, sorted(FIRST_REPORTED)]).fetchall()

    # The best one last: first those that a later year's report shows, from the newest report to the
    # oldest, and then those of the year's own report and its amendments
    def order(row: tuple) -> tuple:
        x, comparative = Figure(*row[:-1]), row[-1]
        day = x.filed.toordinal()
        return x.period, x.period_end, not comparative, -day if comparative else day

    figures = [Figure(*row[:-1]) for row in sorted(rows, key=order)]
    own = {row[0] for row in con.execute(
        "SELECT DISTINCT fiscal_year FROM financials_versions WHERE company_id = ? "
        "AND item = 'net_income' AND NOT is_comparative", [company_id]).fetchall()}
    with_eps = {row[0] for row in rows if row[2] == "eps_diluted" and not row[-1]}
    return figures, own - with_eps


# The EPS of each year as the next year's report shows it, which reveals share splits
def _next_reports(con, company_id: str) -> list[Figure]:
    rows = con.execute(
        "SELECT v.fiscal_year, v.period_end, 'eps_next', v.value, v.unit, v.source_tag, "
        "v.filing_id, v.form, v.filed_date FROM financials_versions v "
        "JOIN filings f USING (filing_id) WHERE v.company_id = ? AND v.item = 'eps_diluted' "
        "AND f.fiscal_year = v.fiscal_year + 1 ORDER BY v.fiscal_year, v.filed_date",
        [company_id]).fetchall()
    return [Figure(*row) for row in rows]


# The same for the average share count, for companies without a tagged EPS (Trip.com)
def _split_by_count(con, company_id: str, data: CompanyData, fy: int) -> float:
    first = data.get("shares_diluted_avg", fy)
    later = con.execute(
        "SELECT v.value FROM financials_versions v JOIN filings f USING (filing_id) "
        "WHERE v.company_id = ? AND v.item = 'shares_diluted_avg' AND v.fiscal_year = ? "
        "AND f.fiscal_year = v.fiscal_year + 1 ORDER BY v.filed_date DESC",
        [company_id, fy]).fetchone()
    if not first or not later:
        return 1.0
    change = later[0] / 1e6 / first
    return next((ratio for ratio in SPLIT_RATIOS if abs(change / ratio - 1) < 0.01), 1.0)


# Returns the newest figures of each period, and all of the parts for the Sources sheet
def _load_ltm(con, company_id: str, data: CompanyData) -> tuple[Figures, list[Figure]]:
    status = con.execute("SELECT reports_on, ltm_split, ltm_problem, ltm_notes, has_interim, "
                         "newer_report FROM updates WHERE company_id = ?", [company_id]).fetchone()
    data.has_interim = bool(con.execute("SELECT count(*) FROM filings WHERE company_id = ? "
                                        "AND source = 'edgar'", [company_id]).fetchone()[0])
    if not status or status[3] is None:  # stored by an older version of the program
        return {}, []
    (data.reports_on, ltm_split, data.ltm_problem, notes, has_interim,
     data.newer_report) = status
    if has_interim is not None:  # some companies at the SEC have annual reports only (20-F)
        data.has_interim = has_interim
    data.interim_read = data.has_interim
    rows = con.execute(
        "SELECT part, split, period, period_end, item, value, unit, source_tag, filing_id, form, "
        "filed_date FROM ltm_figures WHERE company_id = ? ORDER BY period, item, period_end",
        [company_id]).fetchall()
    rows = [(part, split, Figure(*columns)) for part, split, *columns in rows]
    at_year_end = [x for _, _, x in rows if x.period == YEAR_END]
    rows = [row for row in rows if row[2].period != YEAR_END]
    if not rows:
        return {}, []
    year_ends = {x.period_end for part, _, x in rows if x.period == LTM and part == FULL_YEAR}
    if (data.year_end[data.years[-1]] not in year_ends
            or any(_currency(x.unit) not in (None, data.currency) for _, _, x in rows)):
        data.ltm_problem = "its figures do not fit together with the last annual report"
        return {}, []

    data.ltm_split = ltm_split
    parts: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    figures, sources = {}, []
    for part, split, x in rows:
        value = _display(x.item, x.value / split if x.item in PER_SHARE_ITEMS else x.value * split)
        # some reports tag costs as negative numbers
        parts[x.period, x.item][part] = abs(value) if x.item in COSTS else value
        sources.append(x)
        if part == NEWEST:
            figures[x.period, x.item] = x
    data.ltm = dict(parts)
    last = data.years[-1]
    if not any(data.get(item, last) for item in SECURITIES):
        for x in at_year_end:
            data.set(x.item, last, _display(x.item, x.value))
            figures[last, x.item] = x._replace(period=last)
            sources.append(figures[last, x.item])
    _set_ltm_dates(data, rows)
    for (period, item), p in data.ltm.items():
        if item not in DEBT_ITEMS:
            data.set(item, period, p[NEWEST] if NEWEST in p else p[FULL_YEAR] - p[MINUS] + p[PLUS])
    _set_ltm_debt(data, figures)

    data.notes += [f"{data.label(LTM)}: {note}" for note in notes.splitlines()]
    data.buybacks_unknown = any(n.startswith("Share buybacks is blank") for n in notes.splitlines())
    if ltm_split is None:
        data.notes.append(f"It is not clear from the reports whether the shares have been split "
                          f"between the last annual report and {data.label(LTM)}.")
    return figures, sources


def _set_ltm_dates(data: CompanyData, rows: list[tuple[str, float, Figure]]) -> None:
    ends = {(x.period, part): x.period_end for part, _, x in rows if x.item == "total_assets"}
    newest = data.year_end[LTM] = ends[LTM, NEWEST]
    for period, back in YEARS_BACK.items():
        if back and any(x.period == period for _, _, x in rows):
            data.year_end[period] = ends.get((period, NEWEST)) or newest.replace(
                year=newest.year - back, day=min(newest.day, 28))
    data.ltm_ends = {(x.period, part): x.period_end for part, _, x in rows if part in (MINUS, PLUS)}
    for period in YEARS_BACK:
        if (period, PLUS) not in data.ltm_ends:
            continue
        days = (data.ltm_ends[period, PLUS] - data.ltm_ends[period, MINUS]).days
        if abs(days - 365) > 5:
            data.notes.append(
                f"{data.label(period)} covers {days} days, because the company's quarters do not "
                f"end on the same date every year. This alone changes its revenue, profits and "
                f"cash flows by about {days / 365.25 - 1:+.1%}.".replace("-", "−"))


def _set_ltm_debt(data: CompanyData, figures: Figures) -> None:
    for period in (p for p in YEARS_BACK if p in data.year_end):
        found = {item: x for (p, item), x in figures.items() if p == period}
        if debt := _debt_of(found, notes_tagged=True):
            debt = drop_partial_years({**data.debt, period: debt})[period]
            if debt.problem and "debt_principal" in found:  # CoreWeave
                principal = found["debt_principal"].value / 1e6
                debt = replace(debt, problem=f"{debt.problem}. The amount to be repaid is tagged: "
                                             f"{principal:,.0f} million")
            _set_debt(data, period, debt)
    # GE Vernova's annual reports tag only short-term debt, its interim reports the rest too
    for fy, debt in drop_partial_years(data.debt).items():
        if debt.problem and not data.debt[fy].problem:
            _remove_debt(data, fy, data.debt[fy])
            _set_debt(data, fy, debt)
    if LTM not in data.debt and data.years[-1] in data.debt:  # AIG
        data.notes.append(f"Debt {data.label(LTM)} is left blank: the newest report tags no debt that "
                          "the program knows.")
    _note_missing_leases(data)


def _remove_debt(data: CompanyData, period: int | str, debt: Debt) -> None:
    for item in debt.components:
        del data.values[item][period]
        if not data.values[item]:
            del data.values[item]
    name = data.period_name(period)
    data.notes = [n for n in data.notes if not n.startswith(f"Debt {name}:")]


# McDonald's tags its finance leases in the annual report only
def _note_missing_leases(data: CompanyData) -> None:
    last, newest = (data.debt.get(p) for p in (data.years[-1], LTM))
    if not last or not newest or not newest.components:
        return
    before, now = (sum(value for item, value in debt.components.items() if item in LEASE_ITEMS)
                   for debt in (last, newest))
    if before > ROUNDING * sum(last.components.values()) and not now:
        data.notes.append(f"Debt {data.label(LTM)}: without finance leases, which the newest report "
                          f"does not tag. They were {before / 1e6:,.0f} million at the end of "
                          f"FY{data.years[-1]}.")


def _debt_of(figures: dict[str, Figure], notes_tagged: bool) -> Debt | None:
    liabilities = figures.get("current_liabilities")
    return evaluate({item: (x.value, x.tag) for item, x in figures.items()},
                    notes_tagged=notes_tagged,
                    current_liabilities=liabilities.value if liabilities else None)


def _set_debt(data: CompanyData, period: int | str, debt: Debt) -> None:
    data.debt[period] = debt
    for item, value in debt.components.items():
        data.set(item, period, value / 1e6)
    name = data.period_name(period)
    data.notes += [f"Debt {name}: {note}" for note in debt.notes]
    if debt.problem:
        data.notes.append(f"Interest-bearing debt {name} is left blank: {debt.problem}.")


# Each year's debt comes from one filing only, see debt.py
def _load_debt(con, company_id: str, data: CompanyData) -> Figures:
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM financials_versions WHERE company_id = ? "
        "AND list_contains(?, item) ORDER BY filed_date DESC, filing_id DESC",
        [company_id, [*DEBT_ITEMS, "current_liabilities"]]).fetchall()
    filings: dict[int, dict[str, dict[str, Figure]]] = defaultdict(lambda: defaultdict(dict))
    for x in (Figure(*row) for row in rows):
        if (x.period in data.years and x.period_end == data.year_end[x.period]
                and x.unit == data.currency):
            filings[x.period][x.filing_id][x.item] = x

    chosen: dict[int, Debt] = {}
    figures: Figures = {}
    for fy, by_filing in filings.items():
        candidates = []
        for filing_id, items in by_filing.items():
            if debt := _debt_of(items, notes_tagged=filing_id.startswith("edgar:")):
                candidates.append((debt, items))
        if candidates:
            chosen[fy] = choose([debt for debt, _ in candidates])
            items = next(items for debt, items in candidates if debt is chosen[fy])
            figures |= {(fy, item): x for item, x in items.items()
                        if item in DEBT_ITEMS and not item.startswith("lease_room")}
    data.debt = drop_partial_years(chosen)
    for fy, debt in sorted(data.debt.items()):
        _set_debt(data, fy, debt)
    return figures


def _list(periods) -> str:
    return ", ".join(map(str, periods))


# The latest figures are used, so a corrected year can be on another basis than the one before it
def _restatements(con, company_id: str, data: CompanyData, figures: Figures) -> None:
    rows = con.execute(
        "SELECT fiscal_year, item, value, unit FROM financials_versions WHERE company_id = ? "
        "AND NOT is_comparative ORDER BY filed_date DESC", [company_id]).fetchall()
    # the earliest report is last and stays
    first = {(fy, item): value for fy, item, value, unit in rows if unit == data.currency}
    for item, label in RESTATABLE.items():
        change = {fy: figures[fy, item].value / first[fy, item] - 1 for fy in data.years
                  if (fy, item) in figures and first.get((fy, item))}
        restated = [fy for fy in change if abs(change[fy]) > RESTATED]
        if not restated:
            continue
        if item == "net_income":
            data.restated_profits = restated
        note = (f"{label} was changed in a later report for "
                + ", ".join(f"FY{fy} ({change[fy]:+.1%})".replace("-", "−") for fy in restated)
                + ". The latest figures are shown")
        breaks = [fy for fy in restated if fy - 1 in data.years
                  and abs(change[fy] - change.get(fy - 1, 0.0)) > RESTATED]
        if breaks:
            note += ("; the change from the year before is not comparable in "
                     + ", ".join(f"FY{fy}" for fy in breaks))
        if item == "revenue":
            note += ("; margins of these years are not either, if the profit figure was not "
                     "changed too")
            # the 5-year change starts from this fiscal year, or from months just after it
            start = data.years[-1] - 5
            data.revenue_breaks = {fy: change[fy] for fy in restated if fy > start
                                   and abs(change[fy] - change.get(start, 0.0)) > RESTATED}
        data.restated.append(note + ".")


# Total equity and the owners' share of it differ by the non-controlling interests. If only one of
# the two is tagged, the other is calculated.
def _fill_equity(data: CompanyData, figures: Figures) -> None:
    filled = defaultdict(list)
    for period in data.periods:
        total, parent = data.get("total_equity", period), data.get("equity_parent", period)
        others = data.get("noncontrolling_interests", period) or 0.0
        if others and _tag(figures, period, "total_equity") == "us-gaap:StockholdersEquity":
            total, parent = None, total  # this tag is the owners' share only
        if parent is None and total is not None:
            data.set("equity_parent", period, total - others)
            filled["Equity of owners of the parent", "total equity less"].append(period)
        elif total is None and parent is not None:
            data.set("equity_parent", period, parent)
            data.set("total_equity", period, parent + others)
            filled["Total equity", "equity of owners of the parent plus"].append(period)
    for (label, how), periods in filled.items():
        data.notes.append(f"{label} is not tagged for {_list(map(data.label, periods))}: shown as "
                          f"{how} non-controlling interests, if any are tagged.")


# Take-Two tagged another amount as its total equity in 2017-2019
def _check_equity(data: CompanyData) -> None:
    corrected = []
    for fy in data.years:
        total, parent, assets, liabilities = (data.get(item, fy) for item in (
            "total_equity", "equity_parent", "total_assets", "total_liabilities"))
        if None in (total, parent, assets, liabilities):
            continue
        others, between = (data.get(item, fy) or 0.0 for item in ("noncontrolling_interests",
                                                                  "temporary_equity"))
        left = assets - liabilities - between
        # a small difference can be a restatement
        if abs(parent + others - left) <= 0.001 * assets and abs(total - left) > 0.02 * assets:
            data.set("total_equity", fy, parent + others)
            corrected.append(fy)
    if corrected:
        data.notes.append(f"Total equity for {_list(corrected)} is that of the owners of the parent "
                          "plus non-controlling interests: the tagged total does not fit total "
                          "assets − total liabilities.")


def _check_values(data: CompanyData) -> None:
    for item, label in COSTS.items():
        by_year = data.values.get(item, {})
        negative = [fy for fy in data.years if by_year.get(fy, 0.0) < 0]
        for fy in negative:
            by_year[fy] = -by_year[fy]
        if negative:
            data.notes.append(f"{label} is tagged as a negative number for {_list(negative)}; "
                              "shown here as a positive one.")
    dps = data.values.get("dividends_per_share", {})
    for fy in data.years:
        eps = data.get("eps_diluted", fy) or data.get("eps_basic", fy)
        if implausible_dividend(dps.get(fy), eps):
            tagged = data.refuse("dividends_per_share", fy, "is not shown: the tagged one is too "
                                 "large for the EPS")
            data.notes.append(f"Dividend per share FY{fy} is left blank: the filing says "
                              f"{tagged:,.2f} with EPS of {eps:,.2f}, probably a unit error.")


# Telefônica Brasil tagged 1.7 million shares for 2017 instead of 1,689 million
def _check_scale(data: CompanyData) -> None:
    for item, label in SCALED.items():
        by_year = {fy: data.get(item, fy) for fy in data.years if data.get(item, fy)}
        for fy in wrong_scale(by_year, both_sides=not item.startswith("shares")):
            data.notes.append(f"{label} FY{fy} is left blank: the tagged {by_year[fy]:,.1f} million "
                              "is about a thousand or a million times off the years next to it.")
            data.refuse(item, fy, "is not shown: the tagged one is a thousand or a million times off")


# SQM tagged the EPS of the year before for 2021, and corrected it a year later
def _check_eps(data: CompanyData) -> None:
    for fy in data.years:
        eps, corrected, shares, profit = (data.get(item, fy) for item in (
            "eps_diluted", "eps_next", "shares_diluted_avg", "net_income"))
        if fy in data.restated_profits or not all((eps, corrected, shares, profit)):
            continue
        if abs(eps * shares / profit - 1) > WRONG_EPS and abs(
                corrected * shares / profit - 1) < UNEVEN_EPS:
            data.set("eps_diluted", fy, corrected)
            data.notes.append(f"Diluted EPS FY{fy} is {corrected:.2f}, from the next report: the "
                              f"{eps:.2f} first reported does not fit net income / shares.")


# The EPS of such a year is from a later report, so a share split in between would change it
def _check_late_eps(data: CompanyData, late: set[int]) -> None:
    counts = {}  # net income / EPS as a multiple of the share count of that time
    for fy in data.years:
        eps, profit = data.get("eps_diluted", fy), data.get("net_income", fy)
        shares = data.get("shares_diluted_avg", fy) or data.get("shares_outstanding", fy)
        if eps and profit and shares:
            counts[fy] = profit / eps / shares
    # Petrobras has 1.75 every year, as its cover page has the ordinary shares only
    usual = median([x for fy, x in counts.items() if fy not in late] or [1.0])
    unclear, split = [], []
    for fy in sorted(late & data.values.get("eps_diluted", {}).keys()):
        change = counts.get(fy, 0.0) / usual
        if any(abs(change / ratio - 1) < 0.05 for ratio in SPLIT_RATIOS):
            split.append(fy)
            for item in ("eps_diluted", "eps_basic"):
                data.refuse(item, fy, "is not shown: only a later report has it, after a share split")
        elif not 0.9 < change < 1.1:
            unclear.append(fy)
    if unclear:
        data.notes.append(f"Diluted EPS for {_list(unclear)} is from a later report, as the year's own "
                          "has none with a tag the program knows. If the shares have been split in "
                          "between, it does not fit that year's share price.")
    if split:
        data.notes.append(f"EPS is left blank for {_list(split)}: only a later report shows it, and "
                          "the shares seem to have been split in between.")


# Honeywell and Stanley Black & Decker tag the profit of their segments as operating income. It is
# more than what profit before tax, interest and other income add up to.
def _check_operating_income(data: CompanyData) -> None:
    checked, too_large = 0, []
    for fy in data.years:
        profit, pretax = data.get("operating_income", fy), data.get("pretax_income", fy)
        debt = data.debt.get(fy)
        if not profit or profit < 0 or pretax is None or debt and debt.problem:
            continue
        checked += 1
        profit -= max(data.get("other_losses", fy) or 0.0, 0.0)
        interest = data.get("interest_expense", fy)
        if interest is None:
            interest = USUAL_INTEREST * sum(debt.components.values()) / 1e6 if debt else 0.0
        left = [profit + (data.get("other_income", fy) or 0.0) - pretax - interest]
        if (other := data.get("nonoperating_income", fy)) is not None:  # with or without interest
            left += [profit + other - pretax, profit + other - pretax - interest]
        if min(left) > UNEXPLAINED * profit:
            too_large.append(fy)
    if len(too_large) < 2 or 2 * len(too_large) <= checked:
        return
    # exchange losses explain a difference in some years, if they are not tagged (Petrobras)
    if not data.us_gaap and len(too_large) < checked:
        return
    del data.values["operating_income"]
    for key in [key for key in data.ltm if key[1] == "operating_income"]:
        del data.ltm[key]
    data.left_blank["operating_income"] = "is reported without some of the costs"
    data.notes.append(f"Operating income is left blank: in {_list(too_large)} the tagged figure is "
                      "much larger than profit before tax, interest and other income allow. It is "
                      "probably the profit of the segments, before the costs shown apart from them.")


# ING has all of its income under the tag of the operating income
def _check_against_revenue(data: CompanyData) -> None:
    profits, revenue = (data.values.get(item, {}) for item in ("operating_income", "revenue"))
    both = [fy for fy in data.years if profits.get(fy) and revenue.get(fy)]
    same = [fy for fy in both if abs(profits[fy] / revenue[fy] - 1) < 0.005]
    if len(same) < 2 or 2 * len(same) <= len(both):
        return
    del data.values["operating_income"]
    for key in [key for key in data.ltm if key[1] == "operating_income"]:
        del data.ltm[key]
    data.left_blank["operating_income"] = "is tagged with the amount of the revenue"
    data.notes.append(f"Operating income is left blank: in {_list(same)} the tagged figure is the "
                      "whole revenue, before any costs.")


# SQM's bonds and loans of 2021 are tagged as more than everything it owed
def _check_debt(data: CompanyData) -> None:
    for p, debt in list(data.debt.items()):
        both, equity = (data.get(item, p) for item in ("total_liabilities_and_equity",
                                                       "total_equity"))
        liabilities = data.get("total_liabilities", p)
        if liabilities is None and both is not None and equity is not None:
            liabilities = both - equity
        total = sum(debt.components.values()) / 1e6
        assets, between = (data.get(item, p) or 0.0 for item in ("total_assets", "temporary_equity"))
        if None in (liabilities, equity) or (
                abs(liabilities + equity + between - assets) > 0.01 * assets):
            continue  # the balance sheet itself is not complete
        if total <= liabilities * (1 + ROUNDING):
            continue
        _remove_debt(data, p, debt)
        _set_debt(data, p, Debt(INCOMPLETE, problem=(
            f"the tagged debt ({total:,.0f} million) is more than all liabilities "
            f"({liabilities:,.0f} million)")))


def _check_preferred_stock(data: CompanyData) -> None:
    for p in data.periods:
        stock, claim = (data.get(item, p) for item in ("preferred_stock", "preferred_liquidation"))
        if claim and data.get("preferred_dividends", p) and (stock or 0.0) < claim / 2:
            data.set("preferred_stock", p, claim)
    newest = data.newest
    dividends, equity, others = (data.get(item, newest) or 0.0 for item in (
        "preferred_dividends", "equity_parent", "noncontrolling_interests"))
    if dividends <= (data.get("preferred_stock", newest) or 0.0):  # Procter & Gamble's is old
        return
    # can also be stock of a subsidiary, which is in the non-controlling interests (Venture Global)
    if others < dividends / HIGH_PREFERRED_YIELD > SMALL_PREFERRED * equity > 0:
        data.preferred_unknown = True


# ConocoPhillips tagged only its ordinary dividend in 2022-2024: 2.11 of the 4.61 paid for 2023
def _check_dividend_per_share(data: CompanyData, figures: Figures) -> None:
    if not data.us_gaap:
        _check_final_dividend(data, figures)
        return

    def paid_and_tagged(p) -> tuple[float, float]:
        dps, shares = data.get("dividends_per_share", p), data.get("shares_diluted_avg", p)
        if not dps or not shares:
            return 0.0, 0.0
        paid, preferred = (data.get(item, p) or 0.0 for item in ("dividends_paid",
                                                                 "preferred_dividends"))
        return paid - preferred, dps * shares

    def too_low(p, before) -> bool:
        now, earlier = paid_and_tagged(p), paid_and_tagged(before)
        # with the year before, as a dividend can be declared in one year and paid in the next
        both = (now[0] + earlier[0], now[1] + earlier[1])
        # preferred dividends can be in the amount paid without a tag of their own (JPMorgan)
        limit = QUARTER_ONLY if data.get("preferred_stock", p) else UNTAGGED_DIVIDENDS
        return now[1] > 0 and all(paid > limit * tagged for paid, tagged in (now, both))

    found = {fy for fy in data.years if too_low(fy, fy - 1)}
    found |= {p for p, back in YEARS_BACK.items()
              if data.years[-1] - back in found and too_low(p, None)}
    if not found:
        return
    texts = []
    for p in (p for p in data.periods if p in found):
        paid, tagged = paid_and_tagged(p)
        dps = data.refuse("dividends_per_share", p, TOO_LOW)
        texts.append(f"{data.label(p)} ({dps:.2f} tagged, about {paid / tagged * dps:.2f} paid)")
    data.notes.append(f"Dividend per share is left blank for {', '.join(texts)}: the tagged figure "
                      "is clearly less than dividends paid / average shares. It can be that of one "
                      "quarter, or without a special or variable dividend.")


# An IFRS company tags the dividend it proposes for the year, and pays it in the next one. If it is
# less than what is paid both in the year and in the next one, it is the final dividend only: Greggs
# tags 0.50 of its 0.69. Then what was paid in the year is used, if it is tagged (ING).
def _check_final_dividend(data: CompanyData, figures: Figures) -> None:
    paid = {}
    for p in data.periods:
        total, profit, eps = (data.get(item, p) for item in (
            "dividends_paid", "net_income", "eps_diluted"))
        shares = data.get("shares_diluted_avg", p) or (profit / eps if profit and eps else None)
        # the amount paid can include the dividends to minority owners, if they are not apart
        if total and shares and (data.get("noncontrolling_interests", p) is None or _tag(
                figures, p, "dividends_paid") != PAID_TO_ALL):
            paid[p] = abs(total) / shares
    dps = data.values.get("dividends_per_share", {})
    in_year = data.values.get("dividend_in_year", {})
    total = {p: x for p in data.periods if (x := paid.get(p) or in_year.get(p))}
    last = data.years[-1]  # what is paid in the next year is not known yet
    share = {fy: max(dps[fy] / total[x] for x in (fy, fy + 1) if x in total) for fy in data.years
             if dps.get(fy) and fy in total and (fy == last or fy + 1 in total)}
    low = {fy for fy, x in share.items() if x < FINAL_ONLY}
    # one low year alone can be right, after a cut or a special dividend
    final: list[int | str] = [
        fy for fy, x in share.items() if x < SURELY_PART and fy != last
        or x < CLOSE_TO_PAID and low & {fy - 1, fy + 1}]
    final += [p for p, back in YEARS_BACK.items() if last - back in final and dps.get(p)
              and dps[p] < FINAL_ONLY * total.get(p, 0.0)]

    def has_whole(p: int | str) -> bool:
        whole = in_year.get(p, 0.0)
        return whole > dps[p] and (p not in paid or abs(whole / paid[p] - 1) < UNTAGGED_DIVIDENDS - 1)

    blank = []
    for p in final:
        if has_whole(p):
            dps[p] = in_year[p]
            data.whole_dividends.append(p)
            figures[p, "dividends_per_share"] = figures[p, "dividend_in_year"]._replace(
                item="dividends_per_share")
            data.sources = [figures[p, x.item] if (x.period, x.item) == (p, "dividends_per_share")
                            else x for x in data.sources]
        else:
            blank.append(p)
    texts = [f"{data.label(p)} ({data.refuse('dividends_per_share', p, TOO_LOW):.2f} tagged, about "
             f"{total[p]:.2f} paid)" for p in blank]
    if texts:
        data.notes.append(f"Dividend per share is left blank for {', '.join(texts)}: the tagged "
                          "figure is clearly less than dividends paid / average shares, so it is "
                          "probably the dividend of a part of the year only.")


# Market cap needs the shares at the year end. Figma's average for 2025 was 337 million, but it had
# 513 million at the end.
def _check_year_end_shares(data: CompanyData) -> None:
    average = data.values.get("shares_diluted_avg", {})
    for fy in data.years:
        now, before = average.get(fy), average.get(fy - 1)
        if not now or not before or data.get("shares_outstanding", fy) is not None:
            continue
        change = now / (before * data.values["split_step"].get(fy - 1, 1.0))
        if not 1 / SHARES_CHANGED < change < SHARES_CHANGED:
            data.shares_unclear.append(fy)
    if data.shares_unclear:
        data.notes.append(
            f"Shares for market cap are left blank for {_list(data.shares_unclear)}: only the "
            "year's average count is usable, and it differs by over 20% from the year before's, "
            "so it can be far from the count at the year end.")


# Twelve months can have a payment too many: Coca-Cola's had five in October 2026
def _check_dividends(data: CompanyData) -> None:
    paid, dps, shares = (data.get(item, LTM) for item in (
        "dividends_paid", "dividends_per_share", "shares_diluted_avg"))
    if not paid or not dps or not shares:
        return
    even = dps * shares
    if abs(paid / even - 1) > UNEVEN_DIVIDENDS:
        data.uneven_dividends = True
        data.notes.append(
            f"Dividends paid in {data.label(LTM)} ({paid:,.0f} million) differ from dividend per "
            f"share × average shares ({even:,.0f} million), usually because the months have one "
            "payment too many or too few. The payout ratio, the shareholder yield and dividends / "
            "free cash flow use the second figure.")


# A bank, an insurer or a broker. The debt and cash that a bank or a broker tags are only a part of
# what it borrows and holds, and Wells Fargo has changed what is in them.
def _check_business(data: CompanyData, figures: Figures) -> None:
    owed, assets = (data.get(item, data.newest) or 0.0 for item in ("customer_payables",
                                                                    "total_assets"))
    data.financial = (bool(data.values.get("financial_business")) or owed > LARGE_PART * assets) and (
        not any(data.get(item, data.newest) for item in ("current_assets", "current_liabilities")))
    if _tag(figures, data.newest, "financial_business") in DEPOSITS:
        owed += data.get("financial_business", data.newest) or 0.0
    if data.financial and owed > LARGE_PART * assets:
        data.notes.append("Interest-bearing debt and cash of a bank or a broker are only the lines that "
                          "the reports tag: short-term borrowing can be missing, deposits of customers "
                          "are not in the debt, and cash is often without deposits in other banks.")


# Current securities count as cash, and as zero where they are not tagged. If the current assets
# show that something is missing, net debt is left blank.
def _check_securities(data: CompanyData) -> None:
    def has_some(p) -> bool:
        return any(data.get(item, p) for item in SECURITIES)

    unknown = data.values.pop("securities_unknown", {})
    if any(has_some(p) for p in data.periods):
        data.unknown_securities = {p: x for p, x in unknown.items() if not has_some(p)}
    if data.unknown_securities:
        found = data.unknown_securities.values()
        amounts = "–".join(f"{x:,.0f}" for x in sorted({min(found), max(found)}))
        data.notes.append(
            f"Net debt is left blank for {_list(map(data.label, data.unknown_securities))}: no "
            "current securities are tagged, although the company has them at other dates, and "
            f"{amounts} million of the current assets has no line the program knows. Securities "
            "count as cash, so net debt could be too high.")
    zero = [data.label(p) for p in data.periods
            if not has_some(p) and p not in data.unknown_securities
            and data.get("current_assets", p) is not None]
    if 0 < len(zero) < len(data.periods) - len(data.unknown_securities):
        data.notes.append(f"No current securities or deposits are tagged apart from cash for "
                          f"{_list(zero)}: they "
                          "count as zero in net debt.")


def _note_sources(data: CompanyData, figures: Figures) -> None:
    def tagged(item: str, tag: str) -> list[int]:
        return [fy for fy in data.years if _tag(figures, fy, item) == tag]

    with_restricted = [data.label(p) for p in data.periods
                       if data.get("cash", p) is not None and _tag(figures, p, "cash") == RESTRICTED_CASH]
    if with_restricted:
        data.notes.append(f"Cash for {_list(with_restricted)} includes restricted cash, if there is "
                          "any: the reports tag only the two together.")
    customers = {data.label(p): data.get("cash_unused", p) for p in data.periods
                 if data.get("cash_unused", p) and data.get("cash", p) is None}
    if customers:
        label = list(customers)[-1]
        data.notes.append(f"Cash is left blank for {_list(customers)}: it is tagged only together with "
                          f"the money of customers ({customers[label]:,.0f} million for {label}).")
    if explored := [fy for fy in data.years if _tag(figures, fy, "capex") == CAPEX_WITH_EXPLORATION]:
        data.notes.append(f"Capital expenditure for {_list(explored)} is the sum of two lines: property, "
                          "plant and equipment, and exploration and evaluation assets.")
    if data.financial:
        data.notes.append("The company is a bank, an insurer or a broker: it owes money to its "
                          "customers, and tags no current assets. Debt and cash are its "
                          "business, so net debt, EV, free cash flow and the figures calculated "
                          "from them are left blank.")
        untagged = [name for item, name in (("operating_income", "operating income"),
                                            ("capex", "capital expenditure"))
                    if not data.values.get(item) and not data.why_refused(item, data.newest)]
        if untagged:
            data.notes.append(f"There is no row for {' and '.join(untagged)}: the reports of this "
                              "company have no such tag.")
    if capex := tagged("capex", CAPEX_WITH_INTANGIBLES):
        data.notes.append(f"Capital expenditure for {_list(capex)} includes intangible assets: the "
                          "company reports them on one line with property, plant and equipment.")
    apart = {fy: data.get("intangibles_bought", fy) for fy in data.years if fy not in capex
             and data.get("capex", fy) and data.get("intangibles_bought", fy)}
    if apart:
        fy = max(apart)
        data.notes.append(f"Capital expenditure for {_list(apart)} is without intangible assets, "
                          f"which the company shows apart ({abs(apart[fy]):,.0f} million in "
                          f"FY{fy}). Free cash flow is higher by as much.")
    whole = [fy for fy in data.years if data.get("noncontrolling_interests", fy)
             and _tag(figures, fy, "net_income").endswith(":ProfitLoss")]
    if whole:
        data.notes.append(f"Net income for {_list(whole)} is the whole profit: the share of the "
                          "owners of the parent is not tagged.")
    costs = tagged("interest_expense", "ifrs-full:FinanceCosts")
    data.finance_costs = data.years[-1] in costs and not data.ltm
    if costs:
        data.notes.append(f"Interest expense is not tagged for {_list(costs)}: total finance "
                          "costs are shown, which can include exchange and hedging losses. "
                          "This lowers interest coverage and raises ROI.")
    if apart := {fy: data.get("development_costs", fy) for fy in data.years
                 if data.get("capex", fy) and data.get("development_costs", fy)}:
        fy = max(apart)
        data.notes.append(f"Capital expenditure for {_list(apart)} is without development costs, "
                          f"which the company shows apart ({abs(apart[fy]):,.0f} million in "
                          f"FY{fy}). Free cash flow is higher by as much.")
    if parts := {fy: data.get("depreciation_part", fy) for fy in data.years
                 if data.get("depreciation_part", fy)
                 and data.get("depreciation_amortization", fy) is None}:
        fy = max(parts)
        data.notes.append(f"Depreciation and amortisation is left blank for {_list(parts)}: the "
                          f"tagged figure ({parts[fy]:,.0f} million in FY{fy}) is only a part, as "
                          "the company has a larger one under a tag of its own.")
        data.left_blank["depreciation_amortization"] = "is tagged only in part"
    paid = [fy for fy in data.years if data.get("dividends_per_share", fy) is not None
            and fy not in data.whole_dividends
            and _tag(figures, fy, "dividends_per_share").startswith(PAID_IN_YEAR)]
    if data.whole_dividends:
        data.notes.append(f"Dividend per share for {_list(data.whole_dividends)} is the larger of two "
                          "tagged figures. It fits the dividends paid, and the smaller one is "
                          "probably only the final dividend.")
    if paid:
        data.notes.append(f"Dividend per share for {_list(paid)} is what was paid in the year, usually "
                          "for the year before: the reports do not tag the dividend for the year.")
    if sold := tagged("depreciation_amortization", ALL_DEPRECIATION):
        data.notes.append(f"Depreciation and amortisation for {_list(sold)} is the part that is in the "
                          "cost of sales: the reports tag no other. If some of it is in other "
                          "costs, EBITDA is a little too low.")
    if summed := tagged("revenue", BANK_REVENUE):
        data.notes.append(f"Revenue for {_list(summed)} is net interest income + other income, as "
                          "banks report it. Their own total can be a little different.")
    impaired = [fy for fy in data.years
                if "Impairment" in _tag(figures, fy, "depreciation_amortization")]
    if impaired:
        data.notes.append(f"Depreciation and amortisation includes write-downs (impairment) for "
                          f"{_list(impaired)}. EBITDA is then before write-downs too, and higher "
                          "than for a company that reports them separately.")


def _tag(figures: Figures, period: int | str, item: str) -> str:
    x = figures.get((period, item))
    return x.tag if x else ""


def _note_share_counts(data: CompanyData, figures: Figures) -> None:
    counted = [data.label(p) for p in data.periods
               if _tag(figures, p, "shares_outstanding").startswith(BALANCE_SHEET_COUNT)]
    if counted:
        data.notes.append(f"Shares outstanding for {_list(counted)} are from the balance sheet: "
                          "the SEC's data has no count from the cover page, usually because it "
                          "lists each share class separately.")
    not_known = [p for p in data.periods if data.get("shares_outstanding", p) is None]
    unused = {data.label(p): data.get("shares_unused", p) for p in not_known
              if data.get("shares_unused", p) and p not in data.shares_unclear
              and _tag(figures, p, "shares_unused").startswith(UNUSED_COUNT)}
    if unused:
        data.notes.append(
            "Market cap uses the average share count for "
            + ", ".join(f"{label} (not {count:,.0f} million)" for label, count in unused.items())
            + ": the balance sheet's count differs from it by over 20%, so it may be of one share "
              "class only or include shares the company has bought back. If many shares have just "
              "been issued, the average and the market cap are too low.")
    issued = [data.label(p) for p in not_known
              if _tag(figures, p, "shares_unused").startswith(ISSUED_COUNT)]
    if issued:
        data.notes.append(
            f"Market cap uses the average share count for {_list(issued)}: the count on the "
            "report's cover page is of all issued shares, also those the company has bought back.")
    trust = {data.label(p): data.get("shares_unused", p) for p in not_known
             if _tag(figures, p, "shares_unused").startswith(TRUST_COUNT)}
    if trust:
        label = list(trust)[-1]
        data.notes.append(
            f"Market cap uses the average share count for {_list(trust)}: the count on the report's "
            f"cover page ({trust[label]:,.0f} million for {label}) is always larger than the one in "
            "EPS by the same share, usually because of shares in a trust for the employees.")
    others = [data.label(p) for p in not_known if data.get("shares_diluted_avg", p)
              and data.label(p) not in {*unused, *issued, *trust} and p not in data.shares_unclear]
    if others:
        data.notes.append(
            f"Market cap uses the average diluted share count for {_list(others)}, as no count at "
            "the end of the period is in the data. It differs from it if shares were issued or "
            "bought back, and includes shares from options and convertible bonds.")


def _note_calculated(data: CompanyData, figures: Figures) -> None:
    def tagged(item: str, tag: str) -> list[int]:
        return [fy for fy in data.years if _tag(figures, fy, item) == tag]

    if corrected := sorted({(x.item, x.period) for x in figures.values()
                            if x.tag.endswith(CORRECTED_UNIT) and x.item in CORRECTED
                            and data.get(x.item, x.period) is not None},
                           key=lambda x: (x[0], str(x[1]))):
        items = {item: [data.label(p) for i, p in corrected if i == item] for item, _ in corrected}
        data.notes += [f"{CORRECTED[item]} for {_list(periods)} is tagged in the wrong unit, such as "
                       "pence as pounds. It is corrected to fit net income or dividends paid."
                       for item, periods in items.items()]
    if unfit := [fy for fy in data.years if data.get("eps_unfit", fy) is not None
                 and data.get("eps_diluted", fy) is None]:
        for fy in unfit:
            data.refused["eps_diluted", fy] = "is not shown: the tagged one does not fit net income / shares"
        data.notes.append(f"Diluted EPS is left blank for {_list(unfit)}: the tagged figure is far "
                          "from net income / shares, or has the wrong sign.")
    if parts := [fy for fy in data.years if _tag(figures, fy, "depreciation_amortization").split(
            " + ")[1:]]:
        data.notes.append(f"Depreciation and amortisation for {_list(parts)} is the sum of "
                          "depreciation and the amortisation of intangible assets, which the "
                          "company reports as separate lines.")
    purchases = [data.label(p) for p in data.periods if (p, "cost_unused") in figures]
    if purchases:
        data.notes.append(f"Cost of revenue and gross profit are left blank for {_list(purchases)}: "
                          "the only cost tagged is that of the oil and gas the company buys to sell, "
                          "without its own production costs.")
    if basic := tagged("shares_diluted_avg", "ifrs-full:WeightedAverageShares"):
        data.notes.append(f"The diluted share count is not tagged for {_list(basic)}: the basic "
                          "average count is shown.")

    def built_from(item: str, *parts: str) -> list[int]:
        return [fy for fy in data.years if data.get(item, fy) is None
                and all(data.get(part, fy) is not None for part in parts)]

    if data.us_gaap and (built := built_from("gross_profit", "revenue", "cost_of_revenue")):
        data.notes.append(f"Gross profit is not tagged for {_list(built)}: calculated as revenue − "
                          "cost of revenue.")
    if built := built_from("total_liabilities", "total_liabilities_and_equity", "total_equity"):
        data.notes.append(f"Total liabilities is not tagged for {_list(built)}: calculated as total "
                          "liabilities and equity − equity.")
    derived = {fy: data.get("eps_diluted", fy) for fy in data.years
               if data.get("shares_diluted_avg", fy) is None and data.get("eps_diluted", fy)}
    if derived:
        worst = max(0.005 / abs(eps) for eps in derived.values())
        data.notes.append(
            f"Average share count not reported for {_list(derived)}: calculated as net income / "
            "diluted EPS. This is the year's average, so it differs from the year-end count if "
            "shares were bought back or issued, and EPS rounding alone can move it by "
            f"{worst:.1%}.")
    if not any(data.get("inventories", p) is not None for p in data.periods):
        data.notes.append("No inventories are tagged in any year, so the quick ratio is blank. "
                          "If the company has none, it equals the current ratio.")


def _split_steps(con, company_id: str, data: CompanyData) -> dict[int, float]:
    steps = {}
    for fy in data.years:
        eps, after = data.get("eps_diluted", fy), data.get("eps_next", fy)
        if eps and after:
            steps[fy] = split_step(eps, after)
        elif data.values.get("eps_diluted"):
            steps[fy] = 1.0
        else:
            steps[fy] = _split_by_count(con, company_id, data, fy)
    if data.ltm:
        steps[data.years[-1]] = data.ltm_split or 1.0
    return steps
