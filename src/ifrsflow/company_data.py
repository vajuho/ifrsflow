"""One company's annual figures, picked from the database for display."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date

import duckdb

PER_SHARE_ITEMS = {"eps_diluted", "dividends_per_share", "eps_next"}
FIRST_REPORTED = {"eps_diluted", "dividends_per_share", "shares_diluted_avg"}


@dataclass
class CompanyData:
    years: list[int]
    values: dict[str, dict[int, float]]   # item -> fiscal year -> value in display units
    year_end: dict[int, date]
    currency: str
    sources: list[tuple]
    notes: list[str] = field(default_factory=list)


def _display(item: str, value: float) -> float:
    """Amounts and share counts in millions; per-share figures as they are."""
    return value if item in PER_SHARE_ITEMS else value / 1e6


_FACT_COLUMNS = ("fiscal_year, period_end, item, value, unit, source_tag, filing_id, form, "
                 "filed_date")


def load_company(con: duckdb.DuckDBPyConnection, company_id: str, years: int) -> CompanyData:
    """Latest (restated) values per fiscal year, except per-share figures and the
    diluted share count, which are taken as first reported in the year's own report,
    so they match the share price of that time. A year with no report of its own
    (the earliest ESEF years) uses the earliest report that shows it as a comparative."""
    latest = con.execute(
        f"SELECT {_FACT_COLUMNS} FROM financials_latest WHERE company_id = ? "
        "ORDER BY fiscal_year, period_end", [company_id]).fetchall()
    versions = con.execute(
        f"SELECT {_FACT_COLUMNS}, is_comparative FROM financials_versions WHERE company_id = ? "
        "AND item IN ('eps_diluted', 'dividends_per_share', 'shares_diluted_avg')",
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

    values: dict[str, dict[int, float]] = {}
    facts: dict[tuple[int, str], tuple] = {}
    year_end: dict[int, date] = {}
    for row in latest:
        fy, period_end, item = row[0], row[1], row[2]
        if item in FIRST_REPORTED:
            continue
        if "/" not in row[4] and row[4] != "shares":  # money items define the fiscal years
            year_end[fy] = max(year_end.get(fy, period_end), period_end)
        values.setdefault(item, {})[fy] = _display(item, row[3])
        facts[(fy, item)] = row
    for row in [*first_reported, *next_report]:  # a later re-filing replaces the earlier
        fy, item = row[0], row[2]
        values.setdefault(item, {})[fy] = _display(item, row[3])
        facts[(fy, item)] = row

    kept = sorted(year_end)[-years:]
    money = Counter(r[4] for r in latest if "/" not in r[4] and r[4] != "shares")
    data = CompanyData(kept, values, year_end, money.most_common(1)[0][0] if money else "",
                       [facts[k] for k in sorted(facts) if k[0] in kept])
    derived = [fy for fy in kept if fy not in values.get("shares_diluted_avg", {})
               and fy in values.get("eps_diluted", {})]
    if derived:
        data.notes.append(
            f"Diluted share count not reported for {', '.join(map(str, derived))}: calculated as "
            "net income / diluted EPS, accurate to the rounding of EPS. / Osakemäärä laskettu: "
            "tilikauden tulos / laimennettu tulos per osake.")
    if not any(fy in values.get("inventories", {}) for fy in kept):
        values["inventories"] = {fy: 0.0 for fy in kept}
        data.notes.append("No inventory tag was reported in any year, so Inventories is shown "
                          "as 0 (Quick ratio equals Current ratio). / Vaihto-omaisuutta ei "
                          "raportoitu minään vuonna, joten se on 0.")
    return data
