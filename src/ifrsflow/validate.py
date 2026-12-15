"""Data-quality checks on normalized rows, one result per filing and period."""
from __future__ import annotations

from collections import defaultdict
from statistics import median

SCALE_FACTOR = 100  # a 100x jump in total assets is a units error, not growth


def check_balance_sheet(assets: float, liabilities: float, equity: float,
                        rel_tol: float = 0.005) -> bool:
    """Accounting identity A = L + E, within a relative tolerance."""
    return _close(assets, liabilities + equity, rel_tol)


def _close(expected: float, actual: float, rel_tol: float = 0.005) -> bool:
    if expected == 0:
        return actual == 0
    return abs(expected - actual) / abs(expected) <= rel_tol


def _result(key, name, status, detail=None) -> dict:
    return {"filing_id": key[0], "period_end": key[1], "check_name": name,
            "status": status, "detail": detail}


def run_checks(rows: list[dict]) -> list[dict]:
    """Checks per (filing_id, period_end):

    * balance_sheet: assets = liabilities + temporary equity + equity (incl. NCI).
      Without total liabilities only assets vs. the reported liabilities-and-equity
      total can be compared; a match is then a skip, since it says nothing about equity.
    * gross_profit: revenue - cost of revenue = gross profit, when all three exist.
    * scale: the current year's total assets are within 100x of the company's
      median, which catches filings tagged in the wrong units (e.g. millions as units).
    * has_total_assets / has_revenue: the filing's own (current) year reports
      total assets and revenue. Comparative periods are not required to be complete.
    """
    periods: dict[tuple, dict[str, float]] = defaultdict(dict)
    statements: dict[tuple, set[str]] = defaultdict(set)
    current: set[tuple] = set()
    for r in rows:
        key = (r["filing_id"], r["period_end"])
        periods[key][r["item"]] = r["value"]
        statements[key].add(r["statement"])
        if r["period_end"] == r["filing_period_end"]:
            current.add(key)

    current_assets = [periods[k]["total_assets"] for k in current
                      if periods[k].get("total_assets")]
    typical = median(abs(a) for a in current_assets) if current_assets else None

    out = []
    for key, v in sorted(periods.items()):
        is_current = key in current
        if "balance" in statements[key]:
            a, li, e = v.get("total_assets"), v.get("total_liabilities"), v.get("total_equity")
            le = v.get("total_liabilities_and_equity")
            if a is not None and li is not None and e is not None:
                total = li + v.get("temporary_equity", 0.0) + e
                ok = check_balance_sheet(a, total - e, e)
                out.append(_result(key, "balance_sheet", "pass" if ok else "fail",
                                   f"assets={a:,.0f} liabilities+equity={total:,.0f}"))
            elif a is not None and le is not None:
                ok = _close(a, le)
                out.append(_result(key, "balance_sheet", "skip" if ok else "fail",
                                   f"no total_liabilities; assets={a:,.0f} "
                                   f"liabilities_and_equity={le:,.0f}"))
            elif is_current:
                out.append(_result(key, "balance_sheet", "skip", "missing items"))

        if is_current and typical and v.get("total_assets"):
            ratio = abs(v["total_assets"]) / typical
            ok = 1 / SCALE_FACTOR <= ratio <= SCALE_FACTOR
            out.append(_result(key, "scale", "pass" if ok else "fail",
                               None if ok else f"total_assets is {ratio:.3g}x the company median"))

        if is_current:
            has_assets = "total_assets" in v
            out.append(_result(key, "has_total_assets", "pass" if has_assets else "fail",
                               None if has_assets else "no total_assets"))
            has_rev = "revenue" in v
            out.append(_result(key, "has_revenue", "pass" if has_rev else "fail",
                               None if has_rev else "no revenue (may use a company-specific tag)"))

        if "income" in statements[key]:
            rev, cost, gp = v.get("revenue"), v.get("cost_of_revenue"), v.get("gross_profit")
            if None not in (rev, cost, gp):
                ok = _close(gp, rev - cost, 0.01)
                out.append(_result(key, "gross_profit", "pass" if ok else "fail",
                                   f"gross_profit={gp:,.0f} revenue-cost={rev - cost:,.0f}"))
    return out
