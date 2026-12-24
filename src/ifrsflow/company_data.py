"""One company's annual figures, picked from the database for the workbook.

Nothing is estimated here. Where a figure is left out, corrected or taken from
elsewhere, a note says so; the notes end up on the workbook's Sources sheet.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

import duckdb

from ifrsflow.debt import DEBT_ITEMS, Debt, choose, drop_partial_years, evaluate
from ifrsflow.validate import implausible_dividend

PER_SHARE_ITEMS = {"eps_diluted", "eps_basic", "dividends_per_share", "eps_next"}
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
RESTATED = 0.02  # smaller changes are not mentioned
SPLIT_RATIOS = (1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)


@dataclass
class CompanyData:
    years: list[int]
    values: dict[str, dict[int, float]]   # item -> fiscal year -> value in display units
    year_end: dict[int, date]
    currency: str
    sources: list[tuple]
    notes: list[str] = field(default_factory=list)
    debt: dict[int, Debt] = field(default_factory=dict)  # fiscal year -> debt.evaluate()
    us_gaap: bool = False
    restated: list[str] = field(default_factory=list)  # also shown on the Ratios sheet

    def get(self, item: str, fy: int) -> float | None:
        return self.values.get(item, {}).get(fy)


def _display(item: str, value: float) -> float:
    """Amounts and share counts in millions; per-share figures as they are."""
    return value if item in PER_SHARE_ITEMS else value / 1e6 + 0.0  # -0.0 -> 0.0


def _currency(unit: str) -> str | None:
    """'EUR' and 'EUR/shares' -> 'EUR'; a share count has none."""
    return None if unit == "shares" else unit.split("/")[0]


_FACT_COLUMNS = ("fiscal_year, period_end, item, value, unit, source_tag, filing_id, form, "
                 "filed_date")


def load_company(con: duckdb.DuckDBPyConnection, company_id: str, years: int) -> CompanyData:
    """Latest (restated) values per fiscal year, except per-share figures and the
    diluted share count, which are taken as first reported in the year's own report,
    so they match the share price of that time. A year with no report of its own
    (the earliest ESEF years) uses the earliest report that shows it as a comparative.
    Debt comes from a single filing per year, see debt.py."""
    latest = con.execute(
        f"SELECT {_FACT_COLUMNS} FROM financials_latest WHERE company_id = ? "
        "ORDER BY fiscal_year, period_end", [company_id]).fetchall()
    versions = con.execute(
        f"SELECT {_FACT_COLUMNS}, is_comparative FROM financials_versions WHERE company_id = ? "
        f"AND item IN ({', '.join(repr(i) for i in sorted(FIRST_REPORTED))})",
        [company_id]).fetchall()
    # preferred version last: comparatives from the latest-filed to the earliest, then
    # the year's own report (its latest amendment wins)
    versions.sort(key=lambda r: (r[0], r[1], not r[9], r[8] if not r[9] else -r[8].toordinal()))
    first_reported = [r[:9] for r in versions]
    # EPS of year t as printed among the comparatives of the report for year t + 1
    next_report = con.execute(
        "SELECT v.fiscal_year, v.period_end, 'eps_next', v.value, v.unit, v.source_tag, "
        "v.filing_id, v.form, v.filed_date FROM financials_versions v "
        "JOIN filings f USING (filing_id) WHERE v.company_id = ? AND v.item = 'eps_diluted' "
        "AND f.fiscal_year = v.fiscal_year + 1 ORDER BY v.fiscal_year, v.filed_date",
        [company_id]).fetchall()

    year_end: dict[int, date] = {}
    currency_of: dict[int, str] = {}
    for fy, period_end, item, _, unit, *_ in latest:
        if "/" not in unit and unit != "shares":  # money items define the fiscal years
            year_end[fy] = max(year_end.get(fy, period_end), period_end)
            if item in ("total_assets", "revenue") or fy not in currency_of:
                currency_of[fy] = unit
    currency = currency_of[max(year_end)] if year_end else ""
    kept = [fy for fy in sorted(year_end) if currency_of[fy] == currency][-years:]

    values: dict[str, dict[int, float]] = {}
    facts: dict[tuple[int, str], tuple] = {}
    for row in [*(r for r in latest if r[2] not in FIRST_REPORTED and r[2] not in DEBT_ITEMS),
                *first_reported, *next_report]:  # a later row replaces an earlier one
        fy, item = row[0], row[2]
        if fy in kept and _currency(row[4]) in (None, currency):
            values.setdefault(item, {})[fy] = _display(item, row[3])
            facts[(fy, item)] = row

    data = CompanyData(kept, values, year_end, currency, [])
    other_currency = sorted(fy for fy in year_end if currency_of[fy] != currency)
    if other_currency:
        data.notes.append(
            f"The company reported in another currency in {_list(other_currency)}; those years "
            f"are left out, because amounts are not converted to {currency}.")
    debt_facts = _load_debt(con, company_id, data)
    data.sources = [row for _, row in sorted({**facts, **debt_facts}.items())]
    data.us_gaap = any(row[5].startswith("us-gaap:") for row in facts.values())
    data.restated = _restatements(con, company_id, data, facts)
    data.notes += data.restated
    _fill_equity(data, facts)
    _check_values(data)
    _note_sources(data, facts)
    values["split_step"] = _split_steps(data)
    return data


def _list(years) -> str:
    return ", ".join(map(str, years))


def _restatements(con, company_id: str, data: CompanyData, facts: dict) -> list[str]:
    """What the company has changed since each year's own report. The latest figures are
    used, so a year can be on another basis than the one before it."""
    first = {(fy, item): value for fy, item, value, unit in con.execute(
        "SELECT fiscal_year, item, value, unit FROM financials_versions WHERE company_id = ? "
        "AND NOT is_comparative ORDER BY filed_date DESC", [company_id]).fetchall()
        if unit == data.currency}  # the earliest report is last and stays
    notes = []
    for item, label in RESTATABLE.items():
        change = {fy: facts[fy, item][3] / first[fy, item] - 1 for fy in data.years
                  if (fy, item) in facts and first.get((fy, item))}
        restated = [fy for fy in change if abs(change[fy]) > RESTATED]
        if not restated:
            continue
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
        notes.append(note + ".")
    return notes


def _load_debt(con, company_id: str, data: CompanyData) -> dict[tuple[int, str], tuple]:
    """Fill data.debt and the debt components of data.values; returns the tagged facts of
    the filing each year's debt comes from."""
    rows = con.execute(
        f"SELECT {_FACT_COLUMNS} FROM financials_versions WHERE company_id = ? "
        f"AND item IN ({', '.join(repr(i) for i in [*DEBT_ITEMS, 'current_liabilities'])}) "
        "ORDER BY filed_date DESC, filing_id DESC", [company_id]).fetchall()
    filings: dict[int, dict[str, dict[str, tuple]]] = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        fy, period_end, item, unit, filing = row[0], row[1], row[2], row[4], row[6]
        if fy in data.years and period_end == data.year_end[fy] and unit == data.currency:
            filings[fy][filing][item] = row

    chosen: dict[int, Debt] = {}
    facts: dict[int, dict[str, tuple]] = {}
    for fy, by_filing in filings.items():
        candidates = []
        for filing, items in by_filing.items():
            liabilities = items.get("current_liabilities")
            debt = evaluate({k: (r[3], r[5]) for k, r in items.items()},
                            notes_tagged=filing.startswith("edgar:"),
                            current_liabilities=liabilities[3] if liabilities else None)
            if debt:
                candidates.append((debt, items))
        if candidates:
            chosen[fy] = choose([debt for debt, _ in candidates])
            facts[fy] = next(items for debt, items in candidates if debt is chosen[fy])

    data.debt = drop_partial_years(chosen)
    for fy, debt in sorted(data.debt.items()):
        for item, value in debt.components.items():
            data.values.setdefault(item, {})[fy] = value / 1e6
        data.notes += [f"Debt FY{fy}: {note}" for note in debt.notes]
        if debt.problem:
            data.notes.append(f"Interest-bearing debt FY{fy} is left blank: {debt.problem}.")
    return {(fy, item): row for fy, items in facts.items() for item, row in items.items()
            if item in DEBT_ITEMS}


def _fill_equity(data: CompanyData, facts: dict) -> None:
    """Total equity and the owners' share of it, where only one of the two is tagged. They
    differ by the non-controlling interests, taken as nil when none are tagged."""
    filled = defaultdict(list)
    for fy in data.years:
        total, parent = data.get("total_equity", fy), data.get("equity_parent", fy)
        nci = data.get("noncontrolling_interests", fy) or 0.0
        if nci and facts.get((fy, "total_equity"), ("",) * 6)[5] == "us-gaap:StockholdersEquity":
            # this tag is the owners' share only
            data.values.setdefault("equity_parent", {})[fy] = total
            data.values["total_equity"][fy] = total + nci
            filled["Total equity", "equity of owners of the parent plus"].append(fy)
        elif parent is None and total is not None:
            data.values.setdefault("equity_parent", {})[fy] = total - nci
            filled["Equity of owners of the parent", "total equity less"].append(fy)
        elif total is None and parent is not None:
            data.values.setdefault("total_equity", {})[fy] = parent + nci
            filled["Total equity", "equity of owners of the parent plus"].append(fy)
    for (label, how), years in filled.items():
        data.notes.append(f"{label} is not tagged for {_list(years)}: shown as {how} "
                          "non-controlling interests, if any are tagged.")


def _check_values(data: CompanyData) -> None:
    """Correct the sign of costs and outflows and drop dividends per share in the wrong unit."""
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
            data.notes.append(f"Dividend per share FY{fy} is left blank: the filing says "
                              f"{dps.pop(fy):,.2f} with EPS of {eps:,.2f}, probably a unit error.")


def _note_sources(data: CompanyData, facts: dict) -> None:
    def tagged(item: str, tag: str) -> list[int]:
        return [fy for fy in data.years if (fy, item) in facts and facts[(fy, item)][5] == tag]

    costs = tagged("interest_expense", "ifrs-full:FinanceCosts")
    if costs:
        data.notes.append(f"Interest expense is not tagged for {_list(costs)}: total finance "
                          "costs are shown, which can include exchange and hedging losses. "
                          "This lowers interest coverage and raises ROI.")
    impaired = [fy for fy in data.years
                if "Impairment" in facts.get((fy, "depreciation_amortization"), ("",) * 6)[5]]
    if impaired:
        data.notes.append(f"Depreciation and amortisation includes write-downs (impairment) for "
                          f"{_list(impaired)}. EBITDA is then before write-downs too, and higher "
                          "than for a company that reports them separately.")
    basic = tagged("shares_diluted_avg", "ifrs-full:WeightedAverageShares")
    if basic:
        data.notes.append(f"The diluted share count is not tagged for {_list(basic)}: the basic "
                          "average count is shown.")
    for item, label, how, parts in (
            ("gross_profit", "Gross profit", "revenue − cost of revenue",
             ("revenue", "cost_of_revenue") if data.us_gaap else (None,)),
            ("total_liabilities", "Total liabilities", "total liabilities and equity − equity",
             ("total_liabilities_and_equity", "total_equity"))):
        built = [fy for fy in data.years if data.get(item, fy) is None
                 and all(data.get(p, fy) is not None for p in parts)]
        if built:
            data.notes.append(f"{label} is not tagged for {_list(built)}: calculated as {how}.")
    derived = {fy: data.get("eps_diluted", fy) for fy in data.years
               if data.get("shares_diluted_avg", fy) is None and data.get("eps_diluted", fy)}
    if derived:
        worst = max(0.005 / abs(eps) for eps in derived.values())
        data.notes.append(
            f"Share count not reported for {_list(derived)}: calculated as net income / diluted "
            "EPS. This is the year's average, so it differs from the year-end count if shares "
            f"were bought back or issued, and EPS rounding alone can move it by {worst:.1%}. / "
            "Osakemäärä laskettu: tilikauden tulos / laimennettu tulos per osake.")
    if not any(data.get("inventories", fy) is not None for fy in data.years):
        data.notes.append("No inventories are tagged in any year, so the quick ratio is blank. "
                          "If the company has none, it equals the current ratio.")


def split_step(eps: float, eps_next: float) -> float:
    """The share split (new shares per old one) that explains why the next year's report
    shows a year's EPS differently, or 1. Both figures are rounded to the cent."""
    if min(abs(eps), abs(eps_next)) < 0.03 or eps * eps_next < 0:
        return 1.0  # too coarse to tell a split from a restatement
    ratio = eps / eps_next
    # what the unrounded figures could at least differ by; less is a restatement
    large, small = sorted((abs(eps), abs(eps_next)), reverse=True)
    if (large - 0.005) / (small + 0.005) < 1.4:
        return 1.0
    fits = [r for s in SPLIT_RATIOS for r in (s, 1 / s)
            if abs(eps - r * eps_next) <= max(0.005 * (1 + r), 0.02 * abs(eps))]
    return min(fits, key=lambda r: abs(ratio / r - 1), default=1.0)


def _split_steps(data: CompanyData) -> dict[int, float]:
    out = {}
    for fy in data.years:
        eps, after = data.get("eps_diluted", fy), data.get("eps_next", fy)
        out[fy] = split_step(eps, after) if eps and after else 1.0
    return out
