from __future__ import annotations

from collections import defaultdict
from statistics import median

from ifrsflow.debt import LEASE_ITEMS
from ifrsflow.tags import SECURITIES

SCALE_FACTOR = 100  # a 100x jump in total assets is a units error, not growth
HIGH_INTEREST = 0.12  # of the debt
LARGER_DEBT = 1.15  # another tagged total / the debt counted
UNCLEAR_DEBT = 0.05  # share of the debt
OTHER_NET_DEBT = 0.15  # share of the debt
UNEVEN_EPS = 0.10  # share of net income
UNEVEN_LTM_EPS = 0.15  # a changing share count moves the sum of the parts too (Waters)
OF_OTHER_OWNERS = ("preferred_stock", "preferred_dividends", "temporary_equity")
Check = tuple[str, str, str | None]  # name, "pass", "fail" or "skip", and the detail


# Tagged in the wrong unit: Inditex's 1.75 as 1,750,000
def implausible_dividend(dps: float | None, eps: float | None) -> bool:
    return bool(dps and eps) and dps > 100 and dps > SCALE_FACTOR * abs(eps)


# The years whose figure is about 1,000 or 1,000,000 times that of the years next to them, or the
# same part of it. A young company can grow as much, so a sum of money needs a year on both sides.
def wrong_scale(by_year: dict[int, float], both_sides: bool) -> list[int]:
    years, wrong = sorted(by_year), []
    for i, fy in enumerate(years):
        near = [abs(by_year[y]) for y in (*years[max(i - 2, 0):i], *years[i + 1:i + 3])]
        if not both_sides:  # share counts change less, and two years in a row can be wrong (SQM)
            near = [abs(x) for x in by_year.values()]
        elif i in (0, len(years) - 1) or max(near) > 10 * min(near):
            continue
        if len(near) < 2 + (not both_sides):
            continue
        ratio = abs(by_year[fy]) / median(near)
        if any(scale / 2 < x < scale * 2 for scale in (1e3, 1e6) for x in (ratio, 1 / ratio)):
            wrong.append(fy)
    return wrong


# What does not fit together in the newest figures of a company, for the Summary
def find_doubts(data) -> list[str]:
    found, period, name = [], data.newest, data.period_name(data.newest)
    assets, liabilities, equity = (data.get(item, period) for item in (
        "total_assets", "total_liabilities", "total_equity"))
    if None not in (assets, liabilities, equity):
        total = liabilities + equity + (data.get("temporary_equity", period) or 0.0)
        if not _close(assets, total, 0.01):
            found.append(f"Assets of {name} ({assets:,.0f} million) are not liabilities + equity "
                         f"({total:,.0f}): a part of the balance sheet is not in the data.")

    debt = sum(data.debt[period].components.values()) / 1e6 if period in data.debt else 0.0
    before = sum(data.debt[data.years[-1]].components.values()) / 1e6 if (
        data.years[-1] in data.debt) else 0.0
    interest, principal = (data.get(item, period) or 0.0 for item in (
        "interest_expense", "debt_principal"))
    if debt and data.us_gaap and not data.financial:
        if interest > HIGH_INTEREST * max(debt, before):
            found.append(f"Interest of {interest:,.0f} million is a lot for a debt of {debt:,.0f}: "
                         "some of the debt may be missing.")
        elif principal > LARGER_DEBT * debt:
            found.append(f"The company also tags a debt of {principal:,.0f} million, more than the "
                         f"{debt:,.0f} counted here: some of it may be missing.")

    found += _debt_doubts(data, debt)

    last = data.years[-1]
    if _uneven_eps(data, last):
        income, eps, shares = _eps_inputs(data, last)
        found.append(f"EPS × shares is {eps * shares:,.0f} million in FY{last}, but net income "
                     f"{income:,.0f}: other owners, such as preferred stock, have a part of it. "
                     "P/E uses EPS.".replace("-", "−"))
    elif period != last and _uneven_eps(data, period, UNEVEN_LTM_EPS) and not any(
            data.get(item, p) for p in (last, period) for item in OF_OTHER_OWNERS):
        income, eps, shares = _eps_inputs(data, period)
        found.append(f"EPS × shares is {eps * shares:,.0f} million in {name}, but net income "
                     f"{income:,.0f}: the EPS or the share count of one of the reports can be "
                     "wrong. P/E uses EPS.".replace("-", "−"))
    return found


def _eps_inputs(data, period: int | str) -> list[float | None]:
    return [data.get(item, period) for item in ("net_income", "eps_diluted", "shares_diluted_avg")]


def _uneven_eps(data, period: int | str, limit: float = UNEVEN_EPS) -> bool:
    income, eps, shares = _eps_inputs(data, period)
    if not income or not eps or not shares:
        return False
    left = income - (data.get("preferred_dividends", period) or 0.0)
    off = min(abs(eps * shares - x) for x in (income, left))
    return off > max(limit * abs(income), 0.006 * shares)


def _debt_doubts(data, debt: float) -> list[str]:
    period = data.newest
    if data.financial or period not in data.debt or data.debt[period].problem:
        return []
    found = []
    leases = data.debt[period].unclear_leases / 1e6
    if leases > UNCLEAR_DEBT * debt:
        found.append(f"Leases of {leases:,.0f} million are added to the debt, but the reports do not "
                     "show if the borrowings already include them.")
    if (tagged := data.get("net_debt_tagged", period)) is not None:
        net = debt - (data.get("cash", period) or 0.0) - sum(
            data.get(item, period) or 0.0 for item in SECURITIES)
        without = net - sum(value for item, value in data.debt[period].components.items()
                            if item in LEASE_ITEMS) / 1e6
        off = max(tagged - net, without - tagged, 0.0)  # some companies leave the leases out
        if off > OTHER_NET_DEBT * debt:
            found.append(f"The company's own net debt is {tagged:,.0f} million, but {net:,.0f} here: "
                         "it counts something differently, or some of the debt or the securities "
                         "are not in the data.".replace("-", "−"))
    drawn = data.get("debt_drawn", period) or 0.0
    if drawn > UNCLEAR_DEBT * debt:
        found.append(f"The company has drawn {drawn:,.0f} million more short-term loans than it "
                     f"repaid this year, but tags no short-term debt: the debt of {debt:,.0f} "
                     "million may lack them.")
    return found


def _close(expected: float, actual: float, rel_tol: float = 0.005) -> bool:
    if expected == 0:
        return actual == 0
    return abs(expected - actual) / abs(expected) <= rel_tol


# Comparative periods need not be complete, so some checks are for the report's own year only
def run_checks(rows: list[dict]) -> list[dict]:
    periods: dict[tuple, dict[str, float]] = defaultdict(dict)
    statements: dict[tuple, set[str]] = defaultdict(set)
    current: set[tuple] = set()
    for r in rows:
        key = (r["filing_id"], r["period_end"])
        periods[key][r["item"]] = r["value"]
        statements[key].add(r["statement"])
        if r["period_end"] == r["filing_period_end"]:
            current.add(key)
    assets = [abs(periods[key]["total_assets"]) for key in current
              if periods[key].get("total_assets")]
    typical = median(assets) if assets else None

    results = []
    for key, values in sorted(periods.items()):
        checks = []
        if "balance" in statements[key]:
            checks += _balance_sheet(values, key in current)
        if key in current:
            checks += _own_year(values, typical)
        if "income" in statements[key]:
            checks += _gross_profit(values)
        results += [{"filing_id": key[0], "period_end": key[1], "check_name": name,
                     "status": status, "detail": detail} for name, status, detail in checks]
    return results


def _check(name: str, ok: bool, detail: str | None = None) -> Check:
    return name, "pass" if ok else "fail", detail


def _balance_sheet(values: dict[str, float], own_year: bool) -> list[Check]:
    assets, liabilities, equity, both = (values.get(item) for item in (
        "total_assets", "total_liabilities", "total_equity", "total_liabilities_and_equity"))
    if None not in (assets, liabilities, equity):
        total = liabilities + values.get("temporary_equity", 0.0) + equity
        return [_check("balance_sheet", _close(assets, total),
                       f"assets={assets:,.0f} liabilities+equity={total:,.0f}")]
    if None not in (assets, both):
        return [("balance_sheet", "skip" if _close(assets, both) else "fail",
                 f"no total_liabilities; assets={assets:,.0f} liabilities_and_equity={both:,.0f}")]
    return [("balance_sheet", "skip", "missing items")] if own_year else []


def _own_year(values: dict[str, float], typical_assets: float | None) -> list[Check]:
    checks = []
    if typical_assets and values.get("total_assets"):
        ratio = abs(values["total_assets"]) / typical_assets
        ok = 1 / SCALE_FACTOR <= ratio <= SCALE_FACTOR
        checks.append(_check("scale", ok, None if ok else
                             f"total_assets is {ratio:.3g}x the company median"))
    if dps := values.get("dividends_per_share"):
        eps = values.get("eps_diluted") or values.get("eps_basic")
        ok = not implausible_dividend(dps, eps)
        checks.append(_check("dividend_scale", ok, None if ok else
                             f"dividend per share {dps:,.2f}, EPS {eps:,.2f}"))
    if "capex" in values:
        ok = values["capex"] >= 0
        checks.append(_check("capex_sign", ok, None if ok else f"capex={values['capex']:,.0f}"))
    ok = "total_assets" in values
    checks.append(_check("has_total_assets", ok, None if ok else "no total_assets"))
    ok = "revenue" in values
    checks.append(_check("has_revenue", ok, None if ok else
                         "no revenue (may use a company-specific tag)"))
    return checks


def _gross_profit(values: dict[str, float]) -> list[Check]:
    revenue, cost, profit = (values.get(item) for item in (
        "revenue", "cost_of_revenue", "gross_profit"))
    if None in (revenue, cost, profit):
        return []
    return [_check("gross_profit", _close(profit, revenue - cost, 0.01),
                   f"gross_profit={profit:,.0f} revenue-cost={revenue - cost:,.0f}")]
