from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from statistics import median

from ifrsflow.debt_facts import (
    add_debt_drawn,
    check_borrowings,
    check_debt,
    check_finance_leases,
    check_leases,
)
from ifrsflow.models import Fact
from ifrsflow.pershare import CLOSE_YEARS, check_per_share
from ifrsflow.sources.esef import oim_date
from ifrsflow.tags import (
    ALL_DEPRECIATION,
    ALL_FINANCIAL_ASSETS,
    AMORTIZATION,
    AMORTIZATION_LINE,
    BALANCE_SHEET_COUNT,
    BANK_CASH,
    BANK_REVENUE,
    BASIC_COUNT,
    CAPEX,
    CAPEX_WITH_EXPLORATION,
    CASH,
    CASH_EQUIVALENTS,
    CASH_LESS_RESTRICTED,
    COMMON_PROFIT,
    CORRECTED_COUNT,
    COVER_COUNT,
    CURRENT_ASSET_LINES,
    CURRENT_ASSETS,
    CUSTOMER_DEPOSITS,
    CUSTOMERS_CASH,
    DEPRECIATION,
    DEPRECIATION_LINES,
    DEPRECIATION_PART,
    DEPRECIATION_PARTS,
    DOUBTFUL_SECURITIES,
    EDGAR_ANNUAL_FORMS,
    EDGAR_INTERIM_FORMS,
    EXPLORATION,
    EXPLORATION_ASSETS,
    FINANCIAL_ASSET_KINDS,
    FOUR_QUARTERS,
    HELD_FOR_SALE,
    IFRS_DEPRECIATION,
    ISSUED_COUNT,
    ISSUED_TAG,
    ITEMS,
    KINDS_OF_REVENUE,
    LEASE_AMORTIZATION,
    LINE_OF_DEPOSITS,
    LINE_TAGS,
    LOSS_TAGS,
    MINORITY_PROFIT,
    NET_BANK_INCOME,
    OTHER_CURRENT_ASSETS,
    OTHER_INVESTMENTS,
    OTHER_LOSSES,
    OUTSTANDING,
    OWN_DEPRECIATION,
    OWNERS_PROFIT,
    PART_OF_COSTS,
    PARTIAL_CAPEX,
    RESTRICTED_CASH,
    RESTRICTED_LINES,
    SECURITIES,
    SECURITIES_TAGS,
    SOLD_DEPRECIATION,
    TRUST_COUNT,
    UNKNOWN_SECURITIES,
    UNUSED_COUNT,
    items_for,
)

EDGAR_TAXONOMIES = ("us-gaap", "ifrs-full", "dei", "srt")
TRUST_REPORTS = 8  # that must show the same difference
IN_TRUST = 0.03  # share of the average count
WITH_RESTRICTED = {CASH_LESS_RESTRICTED, CUSTOMERS_CASH, RESTRICTED_CASH}
MAX_UNKNOWN = 0.10  # of the current assets may be without a known line
# CD Projekt: AdjustmentsForResearchAndDevelopmentExpenseRecognizedAsCostOfSales
OWN_LINES = re.compile(r"(?!ifrs-full)[\w-]+:(AdjustmentsFor\w*)?"
                       r"(Amorti[sz]ation|Depreciation|DevelopmentExpense)")
CORE_DIMENSIONS = {"concept", "entity", "period", "unit", "language"}


# A 52- or 53-week year can end in the first days of January
def fiscal_year(period_end: date) -> int:
    if period_end.month == 1 and period_end.day <= 7:
        return period_end.year - 1
    return period_end.year


def unit_kind(unit: str) -> str | None:
    if re.fullmatch(r"[A-Z]{3}", unit):
        return "money"
    if re.fullmatch(r"[A-Z]{3}/shares", unit):
        return "per_share"
    return "shares" if unit == "shares" else None


# iso4217:EUR/xbrli:shares -> EUR/shares, as in the SEC's data
def _oim_unit(unit: str) -> str:
    return "/".join(part.split(":")[-1] for part in unit.split("/"))


# From annual and interim reports
def edgar_facts(payload: dict) -> list[Fact]:
    facts = []
    for taxonomy in EDGAR_TAXONOMIES:
        for name, body in payload.get("facts", {}).get(taxonomy, {}).items():
            tag = f"{taxonomy}:{name}"
            if not items_for(tag) and tag not in LINE_TAGS:
                continue
            for unit, entries in body.get("units", {}).items():
                if unit_kind(unit) is None:
                    continue
                for e in entries:
                    if e.get("val") is None or e.get("form") not in (
                            EDGAR_ANNUAL_FORMS | EDGAR_INTERIM_FORMS):
                        continue
                    facts.append(Fact(
                        # a parent and its subsidiary can file one report together
                        filing_id=f"edgar:{payload['cik']}:{e['accn']}",
                        form=e["form"],
                        filed_date=date.fromisoformat(e["filed"]),
                        tag=tag,
                        start=date.fromisoformat(e["start"]) if e.get("start") else None,
                        end=date.fromisoformat(e["end"]),
                        value=float(e["val"]),
                        unit=unit,
                    ))
    return facts


# The same after the checks that need annual and interim reports together
def checked_edgar_facts(payload: dict) -> list[Fact]:
    facts = add_ifrs_depreciation(add_depreciation(check_sold_depreciation(edgar_facts(payload))))
    facts = check_per_share(add_owners_profit(facts))
    facts = check_costs(add_bank_revenue(add_other_losses(add_year_dividends(facts))))
    facts = check_partial_capex(add_exploration(check_revenue(facts)))
    facts = check_debt(check_finance_leases(add_debt_drawn(facts)))
    return check_trust_shares(check_leases(check_borrowings(facts)))


# Facts with extra dimensions are breakdowns, such as segments
def xbrl_json_facts(payload: dict, filing_id: str, filed: date) -> list[Fact]:
    facts = []
    for fact in payload.get("facts", {}).values():
        dimensions, value = fact.get("dimensions", {}), fact.get("value")
        if value is None or set(dimensions) - CORE_DIMENSIONS:
            continue
        tag, unit = dimensions.get("concept", ""), _oim_unit(dimensions.get("unit", ""))
        if OWN_LINES.match(tag):
            tag = OWN_DEPRECIATION
        if unit_kind(unit) is None or not (
                items_for(tag) or tag in LINE_TAGS or tag == OWN_DEPRECIATION):
            continue
        start, _, end = dimensions["period"].rpartition("/")
        facts.append(Fact(filing_id, "ESEF", filed, tag,
                          oim_date(start, is_end=False) if start else None,
                          oim_date(end, is_end=True), float(value), unit))
    return facts


# Leaves out share counts that do not fit net income / EPS: averages in thousands or millions
# (NVIDIA until 2011), and counts of one share class or with the company's own shares. The tags
# UNUSED_COUNT and ISSUED_COUNT keep what the notes need.
def check_share_counts(facts: list[Fact]) -> list[Fact]:
    by_eps = _counts_from_eps(facts)
    facts = _without_scaled_averages(facts, by_eps)
    average = _average_counts(facts, by_eps)
    last_day: dict[str, date] = {}  # of the months each filing reports on
    for f in facts:
        if f.tag in ITEMS["net_income"][1]:
            last_day[f.filing_id] = max(f.end, last_day.get(f.filing_id, f.end))
    on_cover = {f.filing_id for f in facts if f.tag in ITEMS["shares_outstanding"][1]
                and f.tag != BALANCE_SHEET_COUNT}
    issued = {(f.filing_id, f.end): f.value for f in facts if f.tag == ISSUED_TAG}
    cover = {f.filing_id: f.value for f in facts if f.tag == COVER_COUNT}
    latest = {f.end: f for f in sorted(facts, key=lambda f: f.filed_date) if f.tag == OUTSTANDING}

    checked = []
    for f in facts:
        expected = average.get((f.filing_id, f.end)) or average.get((None, f.end))
        fits = bool(expected) and expected / 1.2 < f.value < expected * 1.2
        if f.tag == COVER_COUNT and expected and expected < 0.98 * f.value:
            if abs(issued.get((f.filing_id, f.end), 0.0) / f.value - 1) < 0.005:
                f = replace(f, tag=ISSUED_COUNT)
        elif f.tag == OUTSTANDING:
            if expected and not fits:
                continue
            # ING has its issued shares here, and those without its own shares on the cover page
            if f.value == issued.get((f.filing_id, f.end)) and 0 < cover.get(
                    f.filing_id, 0.0) < 0.995 * f.value:
                continue
            # Novo Nordisk tagged 4,510 million for 2023, and a year later 4,458 million
            if 0.95 * f.value < latest[f.end].value < f.value:
                f = replace(f, tag=CORRECTED_COUNT, value=latest[f.end].value)
        elif f.tag == BALANCE_SHEET_COUNT:
            if not expected or f.end != last_day.get(f.filing_id):
                continue
            if not fits:
                if f.filing_id in on_cover:
                    continue
                f = replace(f, tag=UNUSED_COUNT)
        checked.append(f)
    return checked


# Eli Lilly's cover page has 5.5% more shares than its EPS, because EPS leaves out the shares in a
# trust for its employees. New or bought-back shares would not keep the difference the same.
def check_trust_shares(facts: list[Fact]) -> list[Fact]:
    cover = {f.filing_id: f for f in facts if f.tag == COVER_COUNT}
    basic: dict[str, Fact] = {}
    for f in facts:
        if f.start and f.tag == BASIC_COUNT and f.value > 0:
            newest = basic.get(f.filing_id)
            if newest is None or (f.end, f.start) > (newest.end, newest.start):
                basic[f.filing_id] = f
    more = {filing: f.value / basic[filing].value - 1 for filing, f in cover.items()
            if filing in basic}
    last = sorted(more, key=lambda filing: cover[filing].end)[-TRUST_REPORTS:]
    usual = [more[filing] for filing in last]
    if len(last) < TRUST_REPORTS or min(usual) < IN_TRUST or max(usual) - min(usual) > 0.01:
        return facts
    return [replace(f, tag=TRUST_COUNT) if f.tag == COVER_COUNT
            and IN_TRUST < more.get(f.filing_id, 0.0) < max(usual) + 0.01 else f for f in facts]


# Net income / EPS by filing and months
def _counts_from_eps(facts: list[Fact]) -> dict[tuple, float]:
    figures: dict[tuple, dict[str, float]] = defaultdict(dict)
    for f in facts:
        for item, _ in items_for(f.tag):
            if item in ("net_income", "eps_diluted"):
                figures[f.filing_id, f.start, f.end].setdefault(item, f.value)
    return {key: abs(x["net_income"] / x["eps_diluted"]) for key, x in figures.items()
            if x.get("net_income") and x.get("eps_diluted")}


def _without_scaled_averages(facts: list[Fact], by_eps: dict[tuple, float]) -> list[Fact]:
    # a report may lack the EPS (ConocoPhillips, 2018): then the EPS of the same months in another
    # report, or the count on its own cover page
    of_months = {(start, end): count for (_, start, end), count in by_eps.items()}
    cover = {f.filing_id: f.value for f in facts if f.tag == COVER_COUNT}

    def expected(f: Fact) -> float:
        return (by_eps.get((f.filing_id, f.start, f.end)) or of_months.get((f.start, f.end))
                or cover.get(f.filing_id, 0.0))

    usual = median([*cover.values()] or [math.inf])

    # SQM tagged its count of 263 million a thousand times too large
    def fits(f: Fact) -> bool:
        return f.value * 100 > expected(f) and (
            f.value < 100 * expected(f) or f.value < 100 * usual)

    return [f for f in facts if f.tag not in ITEMS["shares_diluted_avg"][1] or fits(f)]


# The average count by (filing, period end), and by (None, period end) as Alphabet's 2016 report has
# no EPS, but its next ones do
def _average_counts(facts: list[Fact],
                    by_eps: dict[tuple, float]) -> dict[tuple[str | None, date], float]:
    tagged = {(f.filing_id, f.start, f.end): f.value for f in facts
              if f.tag in ITEMS["shares_diluted_avg"][1]}
    # Telefônica Brasil has 1.7 million in one report and 1,689 million in the later ones
    same: dict[tuple, list[float]] = defaultdict(list)
    for (_, start, end), count in tagged.items():
        same[start, end].append(count)
    tagged = {key: count for key, count in tagged.items()
              if count * 100 > median(same[key[1:]])}
    average: dict[tuple[str | None, date], float] = {}
    # tagged ones first, then the shortest period: after a listing the average of the quarter
    # is close to the newest count, but that of nine months can be far below it
    counts = sorted({**by_eps, **tagged}.items(), key=lambda x: (
        x[0] not in tagged, x[0][2] - (x[0][1] or date.min)))
    for (filing, _, end), count in counts:
        average.setdefault((filing, end), count)
        average.setdefault((None, end), count)
    return average


# The cost of revenue of an oil company is the oil it buys to sell, without its own production
# (ConocoPhillips)
def check_costs(facts: list[Fact]) -> list[Fact]:
    exploring = {f.filing_id for f in facts if f.tag == EXPLORATION}
    return [replace(f, tag=PART_OF_COSTS)
            if f.filing_id in exploring and f.tag in ITEMS["cost_of_revenue"][1] else f
            for f in facts]


# Adds up depreciation and amortisation when they are separate lines (Intel, GE Vernova). Both must
# be in the interim reports too, as only lines of the cash flow statement are: Tesla's are in the
# notes and not the whole.
def add_depreciation(facts: list[Fact]) -> list[Fact]:
    tags = (DEPRECIATION, AMORTIZATION, AMORTIZATION_LINE, LEASE_AMORTIZATION)
    reports: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start and f.tag in tags:
            reports[f.filing_id, f.start, f.end, f.unit][f.tag] = f
    totals = {tag for tag in ITEMS["depreciation_amortization"][1] if tag.startswith("us-gaap:")}
    tagged: dict[tuple, list[float]] = defaultdict(list)
    for f in facts:
        if f.tag in totals and f.start:
            tagged[f.filing_id, f.start, f.end, f.unit].append(abs(f.value))

    def amount(key: tuple, tag: str) -> float:
        return reports[key][tag].value if tag in reports[key] else 0.0

    # Grainger tags a total that has the use of its rented buildings in it, 82 of 330
    def with_leases(key: tuple, value: float) -> bool:
        leases = amount(key, LEASE_AMORTIZATION)
        return leases > 0 and any(x < value and abs(value - leases - x) <= 0.05 * x
                                  for x in tagged[key])

    kept, has_total = [], set()
    for f in facts:
        key = (f.filing_id, f.start, f.end, f.unit)
        if f.tag in totals and f.start:
            depreciation, amortization = (amount(key, tag) for tag in (DEPRECIATION, AMORTIZATION))
            # Comfort Systems tags its depreciation alone as both (62 and 80 of amortisation)
            missing = amortization / 2 if amortization > depreciation / 4 > 0 else 0.0
            largest = max(x for x in tagged[key] if not with_leases(key, x))
            # the notes can have a total of a part (McDonald's, NetApp)
            if with_leases(key, f.value) or abs(f.value) < 0.99 * largest or depreciation and (
                    f.value < 0.99 * depreciation + missing):
                continue
            has_total.add(key)
        kept.append(f)
    return kept + _sums_of_depreciation(reports, has_total)


# It is all of the depreciation only if no report has a larger one next to it (Constellation)
def check_sold_depreciation(facts: list[Fact]) -> list[Fact]:
    largest: dict[tuple, float] = defaultdict(float)
    for f in facts:
        if f.start and (f.tag == DEPRECIATION or f.tag in ITEMS["depreciation_amortization"][1]):
            key = f.filing_id, f.start, f.end
            largest[key] = max(largest[key], abs(f.value))
    sold = [f for f in facts if f.start and f.tag == SOLD_DEPRECIATION]
    if any(largest[f.filing_id, f.start, f.end] > 1.01 * f.value for f in sold):
        return facts
    return facts + [replace(f, tag=ALL_DEPRECIATION) for f in sold]


# The line of the cash flow statement comes first, if it has the amortisation of intangible assets
# (Gilead, Keysight): the amount in the notes can be a part of it
def _sums_of_depreciation(reports: dict[tuple, dict[str, Fact]], has_total: set) -> list[Fact]:
    lines_agree = any(abs(x[AMORTIZATION_LINE].value - x[AMORTIZATION].value)
                      <= 0.1 * x[AMORTIZATION].value for x in reports.values()
                      if {AMORTIZATION, AMORTIZATION_LINE} <= x.keys())
    sums = []
    for amortization, tag in ((AMORTIZATION_LINE, DEPRECIATION_LINES),
                              (AMORTIZATION, DEPRECIATION_PARTS)):
        if amortization == AMORTIZATION_LINE and not lines_agree:
            continue
        both = [parts for key, parts in reports.items()
                if {DEPRECIATION, amortization} <= parts.keys() and key not in has_total]
        in_interim = {parts[DEPRECIATION].start for parts in both
                      if parts[DEPRECIATION].form in EDGAR_INTERIM_FORMS}
        sums += [replace(parts[DEPRECIATION], tag=tag,
                         value=parts[DEPRECIATION].value + parts[amortization].value)
                 for parts in both if parts[DEPRECIATION].start in in_interim]
    return sums


# UMC has two lines and no total
def add_ifrs_depreciation(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start:
            reports[f.filing_id, f.start, f.end, f.unit][f.tag] = f
    return facts + [
        replace(x[first], tag=f"{first} + {second.removeprefix('ifrs-full:')}",
                value=x[first].value + x[second].value)
        for x in reports.values() for first, second in IFRS_DEPRECIATION
        if {first, second} <= x.keys() and x[second].value > 0]


# CD Projekt has 13.8 million under the standard tag and 103.6 million of development costs under its
# own. A breakdown of the total cannot be larger than it, so the tagged one is without them.
def check_depreciation(facts: list[Fact]) -> list[Fact]:
    own: dict[tuple, float] = defaultdict(float)
    for f in facts:
        if f.tag == OWN_DEPRECIATION:
            key = f.filing_id, f.start, f.end
            own[key] = max(own[key], abs(f.value))
    tags = ITEMS["depreciation_amortization"][1]
    return [replace(f, tag=DEPRECIATION_PART)
            if f.tag in tags and own[f.filing_id, f.start, f.end] > abs(f.value) else f
            for f in facts]


# Jabil and WESCO tag only the quarters of the year's dividend in their annual reports
def add_year_dividends(facts: list[Fact]) -> list[Fact]:
    years = {(f.filing_id, f.start, f.end) for f in facts
             if f.tag in ITEMS["net_income"][1] and f.start and f.form in EDGAR_ANNUAL_FORMS
             and (f.end - f.start).days > 340}
    dividends: dict[tuple[str, str], list[Fact]] = defaultdict(list)
    for f in facts:
        if f.start and f.tag in ITEMS["dividends_per_share"][1]:
            dividends[f.filing_id, f.tag].append(f)
    added = []
    for (filing, tag), found in dividends.items():
        for start, end in {(start, end) for report, start, end in years if report == filing}:
            quarters = {f.end: f for f in found if start <= f.end <= end
                        and (f.end - f.start).days < 100 and f.start >= start - timedelta(days=5)}
            if len(quarters) == 4 and not any(f.end == end and (f.end - f.start).days > 340
                                              for f in found):
                added.append(replace(quarters[max(quarters)], tag=f"{tag} {FOUR_QUARTERS}",
                                     start=start, end=end,
                                     value=round(sum(f.value for f in quarters.values()), 6)))
    return facts + added


# Cummins tags its whole profit and the part of the minority owners, but not the rest. The profit
# for the common stock is close to it, but not if it leaves out a business that was sold (PNC, 2020).
def add_owners_profit(facts: list[Fact]) -> list[Fact]:
    whole, sold = ({(f.filing_id, f.start, f.end) for f in facts if f.tag in tags and f.value}
                   for tags in (["us-gaap:ProfitLoss"], ITEMS["discontinued_income"][1]))
    facts = [f for f in facts if f.tag != COMMON_PROFIT
             or (f.filing_id, f.start, f.end) not in whole & sold]
    others = {(f.filing_id, f.start, f.end, f.unit): f.value for f in facts
              if f.tag == MINORITY_PROFIT}
    return facts + [
        replace(f, tag=OWNERS_PROFIT, value=f.value - others[key]) for f in facts
        if f.tag == "us-gaap:ProfitLoss" and (key := (f.filing_id, f.start, f.end, f.unit)) in others]


# Novartis and Sanofi tag their sales of goods, but no total of revenue. It is close enough if
# gross profit and the cost of sales add up to almost the same. NetApp uses the tag of the total for
# the larger of its segments, which the same sum shows.
def check_revenue(facts: list[Fact]) -> list[Fact]:
    lines: dict[tuple, dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f.start:
            lines[f.filing_id, f.start, f.end, f.unit][f.tag] = f.value

    def is_total(f: Fact) -> bool:
        x = lines[f.filing_id, f.start, f.end, f.unit]
        if f.tag == "us-gaap:Revenues":
            total = x.get("us-gaap:GrossProfit", 0.0) + sum(
                [x[tag] for tag in ITEMS["cost_of_revenue"][1] if tag in x][:1])
            customers = x.get("us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax")
            return total != customers or f.value == total
        cost, profit = (x.get(f"ifrs-full:{tag}", 0.0) for tag in ("CostOfSales", "GrossProfit"))
        return cost != 0 and 0.9 <= f.value / (abs(cost) + profit) <= 1.02

    return [f for f in facts
            if f.tag not in ("us-gaap:Revenues", *KINDS_OF_REVENUE) or is_total(f)]


def add_other_losses(facts: list[Fact]) -> list[Fact]:
    losses: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start and f.tag in LOSS_TAGS:
            losses[f.filing_id, f.start, f.end, f.unit][f.tag] = f
    return facts + [
        replace(next(iter(x.values())), tag=OTHER_LOSSES,
                value=sum(LOSS_TAGS[tag] * f.value for tag, f in x.items()))
        for x in losses.values()]


# Ecopetrol shows half of what it invests in its fields on a line of its own
def add_exploration(facts: list[Fact]) -> list[Fact]:
    explored = {(f.filing_id, f.start, f.end, f.unit): f.value for f in facts
                if f.tag == EXPLORATION_ASSETS and f.value}
    return facts + [
        replace(f, tag=CAPEX_WITH_EXPLORATION, value=abs(f.value) + abs(explored[key]))
        for f in facts if f.tag == CAPEX
        and (key := (f.filing_id, f.start, f.end, f.unit)) in explored]


# All of the capital expenditure of a pipeline company, a small part of a real estate company's
def check_partial_capex(facts: list[Fact]) -> list[Fact]:
    parts: dict[str, set[str]] = defaultdict(set)
    for f in facts:
        if f.value and f.tag in OTHER_INVESTMENTS | set(PARTIAL_CAPEX):
            parts[f.filing_id].add(f.tag)
    return [f for f in facts if f.tag not in PARTIAL_CAPEX or len(parts[f.filing_id]) < 2]


# The revenue of a bank is its net interest income and its other income. Its tag for the revenue
# from customers has the fees only.
def add_bank_revenue(facts: list[Fact]) -> list[Fact]:
    parts: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start and f.tag in NET_BANK_INCOME:
            parts[f.filing_id, f.start, f.end, f.unit][f.tag] = f
    added = [replace(next(iter(x.values())), tag=BANK_REVENUE, value=sum(f.value for f in x.values()))
             for x in parts.values() if len(x) == 2]
    # other companies can have both in their notes, for a small part of their business
    tagged: dict[tuple, float] = defaultdict(float)
    for f in facts:
        if f.start and f.tag in ITEMS["revenue"][1]:
            key = f.filing_id, f.start, f.end, f.unit
            tagged[key] = max(tagged[key], f.value)
    beside = [(f.value, tagged[key]) for f in added
              if (key := (f.filing_id, f.start, f.end, f.unit)) in tagged]
    has_deposits = any(f.tag == CUSTOMER_DEPOSITS and f.value for f in facts)
    if not has_deposits and any(total < part for total, part in beside):
        return facts
    if added:
        facts = [f for f in facts if "RevenueFromContractWithCustomer" not in f.tag]
    return facts + added


# TSMC shows its current financial assets on three lines, by the way they are measured. They are
# added up if no line has the total and the current assets have room for them: at amortised cost
# can also mean the receivables.
def add_financial_assets(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start is None and f.tag.startswith("ifrs-full:"):
            reports[f.filing_id, f.end, f.unit][f.tag] = f
    totals = [tag for tag in ITEMS["deposits"][1] if tag not in FINANCIAL_ASSET_KINDS[0]
              and tag not in ("ifrs-full:OtherCurrentFinancialAssets", LINE_OF_DEPOSITS)]
    added = []
    for lines in reports.values():
        kinds = [next((lines[tag] for tag in tags if tag in lines), None)
                 for tags in FINANCIAL_ASSET_KINDS]
        kinds = [f for f in kinds if f]
        current = lines.get("ifrs-full:CurrentAssets")
        if len(kinds) < 2 or not current or any(tag in lines for tag in totals):
            continue
        value = sum(f.value for f in kinds)
        others = sum(lines[tag].value for tag in (
            "ifrs-full:CashAndCashEquivalents", "ifrs-full:CurrentTradeReceivables",
            "ifrs-full:TradeAndOtherCurrentReceivables", "ifrs-full:Inventories") if tag in lines)
        if value + others <= current.value:
            added.append(replace(kinds[0], tag=ALL_FINANCIAL_ASSETS, value=value))
    return facts + added


# Cash is sometimes tagged only with restricted cash. Target's has its short-term investments in it
# too: the current assets have no room for both.
def check_cash(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f.start is None:
            reports[f.filing_id, f.end][f.tag] = f.value
    left_out = set()
    for key, x in reports.items():
        cash, only, investments = (x.get(tag, 0.0) for tag in (
            RESTRICTED_CASH, "us-gaap:Cash", "us-gaap:ShortTermInvestments"))
        if not cash or CASH in x:
            continue
        others = sum(x.get(tag, 0.0) for tag in (
            "us-gaap:InventoryNet", "us-gaap:AccountsReceivableNetCurrent"))
        if 0 < investments < cash and (
                cash + investments + others > x.get("us-gaap:AssetsCurrent", math.inf)):
            left_out.add((*key, "us-gaap:ShortTermInvestments"))
        if 0.8 * cash < only < cash:  # AIG
            left_out.add((*key, RESTRICTED_CASH))
    return [f for f in facts if (f.filing_id, f.end, f.tag) not in left_out]


# Some reports tag cash only together with restricted cash, which is no cash for net debt. Then the cash
# is from another report for the same day, or without the restricted cash that the report tags
# (Chevron). Intercontinental Exchange has 148 billion there: the margin deposits of its customers.
def check_restricted_cash(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, float]] = defaultdict(dict)
    own: dict[str, dict[date, float]] = defaultdict(dict)  # by currency
    owed = {(f.unit, f.end): f.value for f in facts if f.tag == "us-gaap:LiabilitiesCurrent"}
    for f in sorted(facts, key=lambda f: f.filed_date):
        if f.start is None:
            reports[f.filing_id, f.end, f.unit][f.tag] = f.value
            if f.tag == CASH and f.value > 0:
                own[f.unit][f.end] = f.value

    for (_, end, unit), x in reports.items():  # Intercontinental Exchange tags its cash like this
        cash, total = x.get(CASH_EQUIVALENTS), x.get(RESTRICTED_CASH)
        if cash and total and any(x.keys() >= set(tags) and cash + sum(x[tag] for tag in tags) == total
                                  for tags in RESTRICTED_LINES):
            own[unit].setdefault(end, cash)

    bank_days = {f.end for f in facts if f.tag == BANK_CASH}

    # a way of tagging counts if it gives the right cash in most reports that tag both
    def is_right(tags: list[str]) -> bool:
        fits = [abs(x[RESTRICTED_CASH] - x[CASH] - sum(x[tag] for tag in tags)) <= 0.01 * x[CASH]
                for x in reports.values() if {CASH, RESTRICTED_CASH, *tags} <= x.keys()]
        return 2 * sum(fits) > len(fits)

    ways = [tags for tags in RESTRICTED_LINES if is_right(tags)]

    def of_customers(f: Fact) -> bool:
        days = own[f.unit]
        near = min(days, key=lambda day: abs((day - f.end).days), default=None)
        return (near is not None and abs((near - f.end).days) <= CLOSE_YEARS
                and f.value > 10 * days[near]
                and owed.get((f.unit, f.end), 0.0) > f.value / 2)  # it is owed to them

    def checked(f: Fact) -> Fact:
        x = reports[f.filing_id, f.end, f.unit]
        if f.start or f.tag != RESTRICTED_CASH or CASH in x or f.end in bank_days:
            return f
        if f.end in own[f.unit]:
            return replace(f, tag=CASH, value=own[f.unit][f.end])
        if of_customers(f):
            return replace(f, tag=CUSTOMERS_CASH)
        restricted = next((sum(x[tag] for tag in tags) for tags in ways if x.keys() >= set(tags)), 0.0)
        if 0 < restricted < f.value:
            return replace(f, tag=CASH_LESS_RESTRICTED, value=f.value - restricted)
        return f

    return [checked(f) for f in facts]


# Some tags do not say if the securities are current. They are kept only if they are exactly what
# the other lines leave of the current assets (NVIDIA, October 2026). Where none are tagged and a
# part of the current assets has no known line, that part gets the tag UNKNOWN_SECURITIES.
def check_securities(facts: list[Fact]) -> list[Fact]:
    facts = check_restricted_cash(check_cash(add_financial_assets(facts)))
    totals = {(f.filing_id, f.end) for f in facts if f.tag == "us-gaap:ShortTermInvestments"}
    facts = [f for f in facts if f.tag != "us-gaap:OtherShortTermInvestments"
             or (f.filing_id, f.end) not in totals]  # it is a part of them
    reports: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start is None and (f.tag in LINE_TAGS or f.tag in WITH_RESTRICTED):
            reports[f.filing_id, f.end][f.tag] = f

    def amounts(f: Fact, *tags: set[str]) -> list[float]:
        lines = reports[f.filing_id, f.end]
        if CASH not in lines and (cash := WITH_RESTRICTED & lines.keys()):
            lines = {**lines, CASH: lines[cash.pop()]}
        found = [tag for tag in lines if any(tag in group for group in tags)]
        # one tag of an item is its line, the others are in the notes
        for item in SECURITIES:
            same = [tag for tag in ITEMS[item][1] if tag in found]
            found = [tag for tag in found if tag not in same[1:]]
        return [lines[tag].value for tag in found]

    def total(f: Fact) -> float:
        lines = reports[f.filing_id, f.end]
        return next((lines[tag].value for tag in CURRENT_ASSETS if tag in lines), 0.0)

    def is_current(f: Fact) -> bool:
        if f.tag == LINE_OF_DEPOSITS:  # Sampo and Carlsberg have them in their cash
            lines = {tag: value for tag, value in reports[f.filing_id, f.end].items()
                     if tag != f.tag}
            rest = total(f) - sum(x.value for tag, x in lines.items()
                                  if tag in CURRENT_ASSET_LINES | OTHER_CURRENT_ASSETS)
            return 0 < f.value <= 1.001 * rest <= 1.2 * f.value
        rest = total(f) - sum(amounts(f, CURRENT_ASSET_LINES))
        # Coca-Cola tags its assets held for sale in the notes, although they had no line
        return f.value > 0 and any(abs(f.value - x) <= 0.001 * f.value
                                   for x in (rest, rest - sum(amounts(f, HELD_FOR_SALE))))

    facts = [f for f in facts if f.tag not in DOUBTFUL_SECURITIES or is_current(f)]
    dates = {(f.filing_id, f.end) for f in facts if f.tag in SECURITIES_TAGS}  # zero is known too
    unknown = []
    for f in facts:
        if f.tag in CURRENT_ASSETS and (f.filing_id, f.end) not in dates:
            rest = f.value - sum(amounts(f, CURRENT_ASSET_LINES, HELD_FOR_SALE,
                                         OTHER_CURRENT_ASSETS))
            if rest > MAX_UNKNOWN * f.value:
                unknown.append(replace(f, tag=UNKNOWN_SECURITIES, value=rest))
    return facts + unknown
