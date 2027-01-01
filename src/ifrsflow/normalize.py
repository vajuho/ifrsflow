from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from ifrsflow.debt_facts import add_lease_room
from ifrsflow.facts import (
    EDGAR_ANNUAL_FORMS,
    Fact,
    add_ifrs_depreciation,
    check_depreciation,
    check_securities,
    check_share_counts,
    checked_edgar_facts,
    fiscal_year,
    unit_kind,
    xbrl_json_facts,
)
from ifrsflow.models import RawFiling, SourceDataError
from ifrsflow.pershare import check_per_share
from ifrsflow.sources.esef import (
    MAX_ANNUAL_DAYS,
    MIN_ANNUAL_DAYS,
    annual_reports,
    filed_date,
)
from ifrsflow.tags import COMPANY_DEBT, FLOW_STATEMENTS, ITEMS, UNIT_KINDS, items_for


# The figures of each filing's own year and of the years before it that it also shows
def annual_rows(facts: list[Fact], company_id: str, source: str) -> list[dict]:
    by_filing: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        by_filing[f.filing_id].append(f)

    rows = []
    for filing_id, in_filing in by_filing.items():
        cover = [f for f in in_filing if f.start is None and _is_cover(f.tag)]
        balances = [f for f in in_filing if f.start is None and not _is_cover(f.tag)]
        flows = [f for f in in_filing if f.start is not None
                 and MIN_ANNUAL_DAYS <= (f.end - f.start).days <= MAX_ANNUAL_DAYS]
        year_ends = {f.end for f in flows}
        if not flows and balances:
            year_ends = {max(f.end for f in balances)}
        annual = flows + [f for f in balances if f.end in year_ends]
        if not annual:
            continue
        last_year_end = max(year_ends)
        for (period_end, item), f in sorted(_best_facts(annual, cover, last_year_end).items()):
            statement = ITEMS[item][0]
            rows.append({
                "filing_id": filing_id,
                "company_id": company_id,
                "source": source,
                "form": in_filing[0].form,
                "filed_date": min(f.filed_date for f in in_filing),
                "filing_period_end": last_year_end,
                "period_end": period_end,
                "fiscal_year": fiscal_year(period_end),
                "statement": statement,
                "item": item,
                "value": f.value,
                "unit": f.unit,
                "source_tag": f"{f.tag}@{f.end}" if statement == "cover" else f.tag,
            })
    return rows


# One fact for each (period end, item): the one with the first tag of the item, then in the main
# currency of the filing, then from the cover page of the latest date, then the first one
def _best_facts(annual: list[Fact], cover: list[Fact],
                last_year_end: date) -> dict[tuple[date, str], Fact]:
    money = [f.unit for f in annual if unit_kind(f.unit) == "money"]
    currency = Counter(money).most_common(1)[0][0] if money else None
    best: dict[tuple[date, str], tuple[tuple, Fact]] = {}
    # Barrick's cover page has the count of a year before
    cover = [f for f in cover if f.end >= last_year_end - timedelta(days=45)]
    for f in annual + cover:
        for item, priority in items_for(f.tag):
            statement = ITEMS[item][0]
            if unit_kind(f.unit) != UNIT_KINDS.get(item, "money"):
                continue
            if item == "preferred_stock" and f.value == 0:
                continue  # many companies tag a zero every year
            if statement == "cover":
                key, rank = (last_year_end, item), (priority, False, -f.end.toordinal())
            elif (statement in FLOW_STATEMENTS) != (f.start is not None):
                continue
            else:
                key, rank = (f.end, item), (priority, f.unit.split("/")[0] != currency, 0)
                if item == COMPANY_DEBT:
                    rank = (priority, False, -abs(f.value))
                elif item in ("total_equity", "securities_current") and f.value == 0:
                    rank = (len(ITEMS[item][1]), False, 0)  # an empty total (Coca-Cola 2007)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, f)
    return {key: f for key, (_, f) in best.items()}


def _is_cover(tag: str) -> bool:
    return any(ITEMS[item][0] == "cover" for item, _ in items_for(tag))


def normalize_edgar(payload: dict, company_id: str) -> list[dict]:
    facts = [f for f in checked_edgar_facts(payload) if f.form in EDGAR_ANNUAL_FORMS]
    return annual_rows(check_securities(check_share_counts(facts)), company_id, "edgar")


def normalize_esef(index: dict, folder: Path, company_id: str) -> list[dict]:
    facts: list[Fact] = []
    for year_end, attrs, payload in annual_reports(index, folder):
        found = xbrl_json_facts(payload, f"esef:{attrs['fxo_id']}",
                                date.fromisoformat(filed_date(attrs)))
        facts += [f for f in found if f.end <= year_end]  # a later date is a mistake
    facts = check_per_share(check_depreciation(add_ifrs_depreciation(facts)))
    return annual_rows(add_lease_room(check_securities(facts)), company_id, "esef")


def normalize(raw: RawFiling) -> list[dict]:
    path = Path(raw.path)
    try:
        payload = json.loads(path.read_bytes())
    except ValueError:
        raise SourceDataError(f"{path} is damaged; run fetch again without --offline") from None
    if raw.source == "edgar":
        return normalize_edgar(payload, raw.company_id)
    if raw.source == "esef":
        return normalize_esef(payload, path.parent, raw.company_id)
    raise ValueError(f"Unknown source {raw.source!r}")


def detect_standard(rows: list[dict]) -> str | None:
    counts = Counter(r["source_tag"].split(":")[0] for r in rows
                     if r["source_tag"].startswith(("us-gaap:", "ifrs-full:")))
    if not counts:
        return None
    return "IFRS" if counts.most_common(1)[0][0] == "ifrs-full" else "US-GAAP"
