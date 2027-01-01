from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date
from statistics import median

from ifrsflow.models import Fact
from ifrsflow.tags import (
    BALANCE_SHEET_COUNT,
    CONTINUING_EPS,
    CORRECTED_UNIT,
    COVER_COUNT,
    ITEMS,
    OUTSTANDING,
    TAG_TO_ITEMS,
    UNFIT_EPS,
)

SCALES = (100, 1e3, 1e6)  # pence and cents, thousands, millions
CLOSE_YEARS = 800  # days within which share counts are compared
FULL_YEAR = 340  # days
SHARES = "shares"
Key = tuple[str, date, date, str]  # filing, start, end and currency


# Compares EPS with net income / shares, and the dividend per share with dividends paid / shares.
# GSK tags pence as pounds, and Bloom Energy tagged −590.00 for −0.59.
def check_per_share(facts: list[Fact]) -> list[Fact]:
    best: dict[tuple[Key, str], tuple[int, float]] = {}  # the first tag of each item
    for f in facts:
        for item, priority in TAG_TO_ITEMS.get(f.tag, []) if f.start else []:
            if item in ("net_income", "dividends_paid", "shares_diluted_avg",
                        "preferred_dividends"):
                key = _key(f), item
                best[key] = min(best.get(key, (priority, f.value)), (priority, f.value))
    amounts: dict[Key, dict[str, float]] = defaultdict(dict)
    for (key, item), (_, value) in best.items():
        amounts[key][item] = value
    # share counts have no currency, and some companies show their figures in dollars too
    for (filing, start, end, currency), x in amounts.items():
        if currency != SHARES and (count := amounts.get((filing, start, end, SHARES))):
            x.update(count)
    counts = _Counts(facts)
    facts = _check_eps(_without_continuing_eps(facts), amounts, counts)
    return _check_dividends(facts, amounts, counts)


def _key(f: Fact) -> Key:
    return f.filing_id, f.start, f.end, f.unit.split("/")[0]


# Share counts by date, to see if one is a thousand times too large
class _Counts:
    def __init__(self, facts: list[Fact]) -> None:
        self.average = [(f.end, f.value) for f in facts if f.value > 0
                        and f.tag in ITEMS["shares_diluted_avg"][1]]
        self.balance = [(f.end, f.value) for f in facts if f.value > 0
                        and f.tag in (COVER_COUNT, OUTSTANDING, BALANCE_SHEET_COUNT)]

    # The count of the report if it is of the usual size, or that of the closest date
    def usual(self, day: date, tagged: float | None) -> float | None:
        near = [value for counts in (self.balance, self.average) for end, value in counts
                if abs((end - day).days) <= CLOSE_YEARS]
        if not near:
            return None
        typical = median(near)
        if tagged and typical / 10 < tagged < typical * 10:
            return tagged
        fitting = [(abs((end - day).days), value) for end, value in self.average
                   if typical / 10 < value < typical * 10]
        days, value = min(fitting, default=(CLOSE_YEARS + 1, None))
        return value if days <= CLOSE_YEARS and not tagged else None


# "From continuing operations" is the whole EPS if there are no others
def _without_continuing_eps(facts: list[Fact]) -> list[Fact]:
    sold = {f.filing_id for f in facts if f.tag in ITEMS["discontinued_income"][1] and f.value}
    return [f for f in facts if f.tag != CONTINUING_EPS or f.filing_id not in sold]


def _check_eps(facts: list[Fact], amounts: dict[Key, dict[str, float]],
               counts: _Counts) -> list[Fact]:
    ratios: dict[int, float] = {}  # EPS / (net income / shares), by the fact's place in the list
    by_filing: dict[str, list[float]] = defaultdict(list)
    eps_tags = {*ITEMS["eps_diluted"][1], *ITEMS["eps_basic"][1]}
    of_period: dict[tuple, list[Fact]] = defaultdict(list)
    basic: dict[Key, float] = {_key(f): f.value for f in facts
                               if f.start and f.tag in ITEMS["eps_basic"][1]}
    for i, f in enumerate(facts):
        if f.tag not in eps_tags or not f.start:
            continue
        of_period[f.tag, _key(f)[1:]].append(f)
        x = amounts.get(_key(f), {})
        shares = counts.usual(f.end, x.get("shares_diluted_avg"))
        if shares and f.value and x.get("net_income") and not _after_preferred(f.value * shares, x):
            ratios[i] = f.value * shares / x["net_income"]
            by_filing[f.filing_id].append(abs(ratios[i]))

    checked = []
    for i, f in enumerate(facts):
        ratio = ratios.get(i, 1.0)
        scale = next((s for s in SCALES if 0.9 < ratio / s < 1.1), None)
        counted = "shares_diluted_avg" in amounts.get(_key(f), {})
        # Metso has no share count, and 33 for the 0.33 that its next report shows. After a reverse
        # split the later one is larger.
        if not counted and f.value and any(
                0.98 < f.value / 100 / x.value < 1.02 and x.filed_date >= f.filed_date
                for x in of_period.get((f.tag, _key(f)[1:]), ()) if x.value):
            scale = 100
        # the profit of Barclays' shareholders is far less than its net income
        found = by_filing.get(f.filing_id, []) if f.tag in eps_tags else []
        if len(found) > 1 and min(found) > 30 and median(found) < 300:
            scale = 100
        if scale and (scale == 100 or abs(f.value) / scale >= 0.01):
            f = replace(f, tag=f"{f.tag} {CORRECTED_UNIT}", value=round(f.value / scale, 6))
        elif f.tag in eps_tags and (counted and _is_unfit(f.value, ratio) or (
                f.value == 0 and abs(basic.get(_key(f), 0.0)) >= 0.05)):  # Metso, 2020
            f = replace(f, tag=UNFIT_EPS)
        checked.append(f)
    return checked


# A loss per share with a profit is right if the preferred stock gets more than the profit
def _after_preferred(earnings: float, amounts: dict[str, float]) -> bool:
    preferred = abs(amounts.get("preferred_dividends", 0.0))
    left = amounts["net_income"] - preferred
    return preferred > 0 and abs(earnings - left) <= 0.1 * abs(left)


# The wrong sign, or far from net income / shares
def _is_unfit(eps: float, ratio: float) -> bool:
    if abs(eps) < 0.05:
        return False
    return eps > 0 and -1.1 < ratio < -0.9 or abs(ratio) > 50 and abs(eps / ratio) >= 0.01


def _check_dividends(facts: list[Fact], amounts: dict[Key, dict[str, float]],
                     counts: _Counts) -> list[Fact]:
    paid = {key[1:]: x["dividends_paid"] for key, x in amounts.items() if x.get("dividends_paid")}
    eps = {_key(f)[1:]: abs(f.value) for f in facts
           if f.start and f.tag in ITEMS["eps_diluted"][1] and f.value}
    dividend_tags = set(ITEMS["dividends_per_share"][1])

    # the tagged dividend / what was paid per share
    def ratio(f: Fact) -> float | None:
        x, period = amounts.get(_key(f), {}), _key(f)[1:]
        shares = counts.usual(f.end, x.get("shares_diluted_avg"))
        if not shares and x.get("net_income") and period in eps:
            shares = abs(x["net_income"]) / eps[period]
        total = abs(x.get("dividends_paid") or paid.get(period, 0.0))
        return f.value * shares / total if shares and total else None

    def looks_like_pence(f: Fact) -> bool:
        found, profit = ratio(f), eps.get(_key(f)[1:])
        return bool(found and profit) and 20 < found < 150 and f.value > 5 * profit

    # A special dividend can be many times what was paid too, but not year after year. Vodafone's
    # is the interim one only, so it is less than what was paid even in pence.
    in_pence = {f.end for f in facts if f.start and f.tag in dividend_tags and f.value
                and (f.end - f.start).days > FULL_YEAR and looks_like_pence(f)}

    checked, fits = [], defaultdict(list)
    for f in facts:
        if f.start and f.tag in dividend_tags and f.value:
            found = ratio(f)
            if looks_like_pence(f) and (0.85 <= found / 100 <= 1.15 or len(in_pence) > 1):
                f = replace(f, tag=f"{f.tag} {CORRECTED_UNIT}", value=round(f.value / 100, 6))
                found /= 100
            if found and 0.85 <= found <= 1.15 and f.tag.startswith("us-gaap:"):
                fits[_key(f)[1:]].append(f.value)
        checked.append(f)

    # AIG tagged one quarter's dividend for the year, and corrected it in the next report. Citizens
    # has the year's dividend under another tag.
    def is_quarter(f: Fact) -> bool:
        # an IFRS company's proposal is for another year than what it paid
        if f.tag not in dividend_tags or not f.tag.startswith("us-gaap:") or (
                f.end - f.start).days < FULL_YEAR:
            return False
        better = max(fits.get(_key(f)[1:], []), default=0.0)
        found = ratio(f)
        return bool(found) and found < 0.7 and 1.3 * f.value < better < 6 * f.value

    return [f for f in checked if not f.start or not is_quarter(f)]
