from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from itertools import combinations, pairwise

from ifrsflow.debt_facts import short_term_debt_tags
from ifrsflow.facts import (
    EDGAR_ANNUAL_FORMS,
    EDGAR_INTERIM_FORMS,
    Fact,
    check_securities,
    check_share_counts,
    checked_edgar_facts,
    unit_kind,
)
from ifrsflow.normalize import annual_rows
from ifrsflow.sources.esef import MAX_ANNUAL_DAYS, MIN_ANNUAL_DAYS
from ifrsflow.tags import (
    COMPANY_DEBT,
    FLOW_STATEMENTS,
    HELPER_ITEMS,
    ITEMS,
    SECURITIES,
    UNFIT_EPS,
    UNIT_KINDS,
)

LTM, PRIOR, OLD = "LTM", "LTM-1", "LTM-5"  # the last twelve months, one and five years earlier
YEARS_BACK = {LTM: 0, PRIOR: 1, OLD: 5}
FULL_YEAR, MINUS, PLUS, NEWEST = "year", "minus", "plus", "newest"  # the parts of a figure
QUARTER_DIVIDEND = "dividend_newest_quarter"
# lines for property, plant and equipment that differ in name only
SAME_CAPEX = [f"us-gaap:{tag}" for tag in (
    "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
    "PaymentsToAcquireOtherPropertyPlantAndEquipment")]
YEAR_END = "year end"  # what only the interim reports show of the last annual balance sheet
SPLIT_RATIOS = [ratio for n in (1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)
                for ratio in (n, 1 / n)]
MIXED = 0.02  # parts on different bases may move a figure by this share of it
ALIKE = 0.05  # and two restatements for the same reason by this much
EPS_ERROR, EPS_ROUNDING = 0.03, 0.02  # a larger error in the sum of the parts is corrected
AVERAGE_EPS = "net income / average shares"  # the source of an EPS that is not a sum of parts
PER_SHARE_NAMES = {"eps_diluted": "Diluted EPS", "eps_basic": "Basic EPS"}
UNFIT = "the tagged EPS of some of the months does not fit net income / shares"
RAISE = 1.251  # a dividend over 25% larger than the quarter before's may be a special one
SLACK = 10  # days; 52- and 53-week years do not end on the same date
QUARTER = timedelta(days=91)


@dataclass
class LastTwelveMonths:
    rows: list[dict] = field(default_factory=list)
    split: float | None = 1.0  # shares now per share in the last annual report; None: unclear
    problem: str | None = None  # why there are no figures although a newer report exists
    notes: list[str] = field(default_factory=list)
    has_interim: bool = False  # the company files interim reports with figures
    newer_report: str | None = None  # a report whose figures are not in the data


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    def back(self, years: int) -> Period:
        days = timedelta(days=round(365.25 * years))
        return Period(self.start - days, self.end - days)


def note_name(item: str) -> str:
    return PER_SHARE_NAMES.get(item) or item.replace("_", " ").capitalize()


def _near(a: date, b: date, slack: int = SLACK) -> bool:
    return abs((a - b).days) <= slack


# The share split (new shares per old one) that explains why a later report shows another EPS for
# the same period, or 1
def split_step(eps: float, eps_next: float) -> float:
    if min(abs(eps), abs(eps_next)) < 0.03 or eps * eps_next < 0:
        return 1.0  # too coarse to tell a split from a restatement
    ratio = eps / eps_next
    # what the unrounded figures could at least differ by; less is a restatement
    large, small = sorted((abs(eps), abs(eps_next)), reverse=True)
    if (large - 0.005) / (small + 0.005) < 1.4:
        return 1.0
    fits = [r for r in SPLIT_RATIOS
            if abs(eps - r * eps_next) <= max(0.005 * (1 + r), 0.02 * abs(eps))]
    return min(fits, key=lambda r: abs(ratio / r - 1), default=1.0)


# Income and cash flow figures by tag
class _Flows:
    def __init__(self, facts: list[Fact], currency: str) -> None:
        self.by_tag: dict[str, list[Fact]] = defaultdict(list)
        self.report_end: dict[str, date] = {}
        months = {(f.filing_id, f.tag, f.start, f.value) for f in facts
                  if f.start and (f.end - f.start).days < MIN_ANNUAL_DAYS}
        for f in facts:
            # Comfort Systems tagged its first quarter also as the whole year in a 10-Q
            if f.start and f.form in EDGAR_INTERIM_FORMS and (
                    f.end - f.start).days >= MIN_ANNUAL_DAYS and (
                    f.filing_id, f.tag, f.start, f.value) in months:
                continue
            if f.start and f.unit.split("/")[0] in (currency, "shares"):
                self.by_tag[f.tag].append(f)
        core = {*ITEMS["net_income"][1], *ITEMS["revenue"][1]}
        for f in facts:
            if f.start and f.tag in core:
                self.report_end[f.filing_id] = max(f.end, self.report_end.get(f.filing_id, f.end))

    # The last reported figure of a period, or the first one. It can be limited to the report of
    # one date, to what was filed by a day, or to a value.
    def find(self, item: str, tag: str, period: Period, report: date | None = None,
             first: bool = False, by: date | None = None,
             value: float | None = None) -> Fact | None:
        kind = UNIT_KINDS.get(item, "money")
        hits = [f for f in self.by_tag[tag] if unit_kind(f.unit) == kind
                and _near(f.start, period.start) and _near(f.end, period.end)
                and (report is None or _near(self.report_end.get(f.filing_id, date.min), report))
                and (by is None or f.filed_date <= by)
                and (value is None or f.value == value)]
        pick = min if first else max
        return pick(hits, key=lambda f: (f.filed_date, f.filing_id), default=None)

    def any_tag(self, item: str, period: Period, report: date | None = None) -> Fact | None:
        found = (self.find(item, tag, period, report) for tag in ITEMS[item][1])
        return next((f for f in found if f), None)

    # True if the reports show both tags with the same amounts. What they show for the time from
    # `start` to `end` decides, if there is something.
    def same_amounts(self, tag: str, other: str, start: date, end: date) -> bool:
        amounts = {(f.start, f.end, f.unit): f.value for f in self.by_tag[tag]}
        shared = [(f, amounts[key]) for f in self.by_tag[other]
                  if (key := (f.start, f.end, f.unit)) in amounts and f.value]
        slack = timedelta(days=SLACK)
        recent = [(f, x) for f, x in shared if f.start >= start - slack and f.end <= end + slack]
        return bool(shared) and all(f.value == x for f, x in recent or shared)


# The last full year and the part of the next year reported so far
def _periods(facts: list[Fact]) -> tuple[Period, Period] | None:
    for item in ("net_income", "revenue"):  # all dates of a report follow its income statement
        flows = [f for f in facts if f.start and f.tag in ITEMS[item][1]]
        years = [f for f in flows if f.form in EDGAR_ANNUAL_FORMS
                 and MIN_ANNUAL_DAYS <= (f.end - f.start).days <= MAX_ANNUAL_DAYS]
        if not years:
            continue
        year = max(years, key=lambda f: f.end)
        so_far = [f for f in flows if f.form in EDGAR_INTERIM_FORMS and f.end > year.end
                  and _near(f.start, year.end, 8) and 75 <= (f.end - f.start).days <= 290]
        if so_far:
            newest = max(so_far, key=lambda f: f.end)
            return Period(year.start, year.end), Period(newest.start, newest.end)
    return None


# A split changes the figures of the same months from one report to the next year's. A merger or a
# buyback changes the share count, but not that of past months.
class _Splits:
    def __init__(self, flows: _Flows, year: Period, so_far: Period) -> None:
        self.flows, self.year, self.so_far = flows, year, so_far
        self.since_annual = self._since_annual()

    # The split between the report of this period and the one a year later, None if unclear
    def step(self, period: Period) -> float | None:
        later = period.back(-1).end
        old, new = (self.flows.any_tag("shares_diluted_avg", period, r)
                    for r in (period.end, later))
        eps_old, eps_new = (self.flows.any_tag("eps_diluted", period, r)
                            for r in (period.end, later))
        by_eps = split_step(eps_old.value, eps_new.value) if eps_old and eps_new else None
        if not (old and new and old.value > 0 and new.value > 0):
            return by_eps
        ratio = new.value / old.value
        if abs(ratio - 1) <= 0.03:
            return 1.0
        near = [r for r in SPLIT_RATIOS if abs(ratio / r - 1) <= 0.01]
        ratio = near[0] if near else ratio
        if eps_old and eps_new:
            expected, rounding = eps_old.value / ratio, 0.006 * (1 + 1 / ratio)
            if abs(expected - eps_new.value) > rounding + 0.03 * abs(eps_new.value):
                # the count was corrected, or something else that is no split
                return 1.0 if abs(eps_old.value - eps_new.value) <= 0.011 else None
        return ratio

    def _count(self, period: Period, report: date) -> float | None:
        if shares := self.flows.any_tag("shares_diluted_avg", period, report):
            return shares.value
        income = self.flows.any_tag("net_income", period, report)
        eps = self.flows.any_tag("eps_diluted", period, report)
        return income.value / eps.value if income and eps and eps.value else None

    # The split between the last annual report and the newest one
    def _since_annual(self) -> float | None:
        last_year = self.so_far.back(1)
        step = self.step(last_year)
        if step == 1.0:
            return 1.0
        annual = self._count(self.year, self.year.end)
        if step is None:  # no report from a year ago to compare with
            now = self._count(last_year, self.so_far.end)
            return 1.0 if annual and now and 1 / 1.4 < now / annual < 1.4 else None
        before = self._count(last_year, last_year.end)
        if not annual or not before or annual / before <= 0:
            return None
        # the annual report came in between: is it on the old or the new basis?
        moved = abs(math.log(annual / before))
        return step if moved < abs(math.log(annual / before / step)) else 1.0

    # New shares per share in the period's own report
    def to_today(self, period: Period) -> float | None:
        annual = (period.end - period.start).days >= MIN_ANNUAL_DAYS
        last = self.year.end if annual else self.so_far.end
        total = self.since_annual if annual else 1.0
        while total is not None and period.end < last - timedelta(days=SLACK):
            step = self.step(period)
            total = None if step is None else total * step
            period = period.back(-1)
        return total


# Last full year - the same months of last year + this year so far, and the same one and five years
# earlier. The parts are kept apart, so that the workbook can show them.
def last_twelve_months(payload: dict, company_id: str) -> LastTwelveMonths:
    facts = check_securities(check_share_counts(checked_edgar_facts(payload)))
    annual_ends = [f.end for f in facts if f.form in EDGAR_ANNUAL_FORMS and f.start
                   and (f.end - f.start).days >= MIN_ANNUAL_DAYS]
    if not annual_ends:
        return LastTwelveMonths()
    interim_ends = [f.end for f in facts if f.form in EDGAR_INTERIM_FORMS and f.start]
    # a company with 20-F reports may have no interim ones, or none any more
    has_interim = any(end > max(annual_ends) - timedelta(days=365) for end in interim_ends)
    periods = _periods(facts)
    if not periods:
        problem = None
        if any(end > max(annual_ends) + timedelta(days=60) for end in interim_ends):
            problem = "its profit figures could not be matched with the last fiscal year"
        return LastTwelveMonths(has_interim=has_interim, problem=problem)

    year, so_far = periods
    money = [f.unit for f in facts if _near(f.end, so_far.end) and unit_kind(f.unit) == "money"]
    currency = max(sorted(set(money)), key=money.count)  # not empty: net income or revenue
    flows = _Flows(facts, currency)
    builder = _Builder(company_id, flows, year, so_far, short_term_debt_tags(facts))
    for item, (statement, _) in ITEMS.items():
        if statement not in FLOW_STATEMENTS or item in ("shares_diluted_avg", "cost_unused"):
            continue
        if UNIT_KINDS.get(item) == "per_share":
            builder.add_per_share(item)
        else:
            builder.add_amount(item)
    builder.add_share_counts()
    builder.add_quarter_dividend()
    for column in YEARS_BACK:
        builder.add_balance(facts, column)
    builder.add_year_end_securities(facts)

    newest = [r for r in builder.rows if r["period"] == LTM]
    problem = None
    if not any(r["item"] == "total_assets" for r in newest):
        problem = "its balance sheet could not be read"
    elif not any(r["part"] == FULL_YEAR for r in newest):
        if any(flows.any_tag(item, so_far.back(1)) for item in ("net_income", "revenue")):
            problem = "none of its figures can be combined with the last annual report"
        else:
            problem = ("no report has the same months of last year, which are needed for the last "
                       "twelve months")
    if problem:
        return LastTwelveMonths(has_interim=True, problem=problem)
    return LastTwelveMonths(builder.rows, builder.splits.since_annual, notes=builder.notes,
                            has_interim=True)


class _Builder:
    def __init__(self, company_id: str, flows: _Flows, year: Period, so_far: Period,
                 short_term_debt: set[str]) -> None:
        self.company_id, self.flows = company_id, flows
        self.year, self.so_far = year, so_far
        self.short_term_debt = short_term_debt  # tags
        self.splits = _Splits(flows, year, so_far)
        self.rows: list[dict] = []
        self.notes: list[str] = []
        self.mixed: set[tuple[str, str]] = set()  # (column, item) left blank because of restatements

    def _parts(self, column: str) -> tuple[tuple[str, Period], ...]:
        back = YEARS_BACK[column]
        return ((FULL_YEAR, self.year.back(back)), (MINUS, self.so_far.back(back + 1)),
                (PLUS, self.so_far.back(back)))

    def _add(self, column: str, part: str, item: str, fact: Fact, split: float = 1.0) -> None:
        self.rows.append({
            "company_id": self.company_id, "period": column, "part": part, "item": item,
            "value": fact.value, "split": split, "unit": fact.unit, "source_tag": fact.tag,
            "period_start": fact.start, "period_end": fact.end, "filing_id": fact.filing_id,
            "form": fact.form, "filed_date": fact.filed_date})

    def _note(self, item: str, why: str) -> None:
        if item in HELPER_ITEMS:
            return
        self.notes.append(f"{note_name(item)} is blank: {why}.")

    # The tag of the last full year, and others that are used for the same amounts
    def _tags(self, item: str, column: str = LTM) -> list[str]:
        tags = ITEMS[item][1]
        main = next((t for t in tags if self.flows.find(item, t, self.year)), None)
        if main is None:
            return []
        (_, year), _, (_, so_far) = self._parts(column)
        plain = main.split(" (")[0]  # without "(sum of four quarters)" or "(unit corrected)"
        same = [main, *(t for t in tags if t != main and (
            t.split(" (")[0] == plain or self.flows.same_amounts(main, t, year.start, so_far.end)))]
        if item == "capex" and main in SAME_CAPEX:
            same += self._other_capex(tags, year, so_far)
        return same

    # WEC has its capital expenditure under one tag in the annual reports and another in the interim
    # ones. They mean the same if no report has both.
    def _other_capex(self, tags: list[str], year: Period, so_far: Period) -> list[str]:
        reports = [{f.filing_id for f in self.flows.by_tag[t] if f.value and f.end >= year.start
                    and f.end <= so_far.end} for t in SAME_CAPEX]
        if any(a & b for a, b in combinations(reports, 2)):
            return []
        return [t for t in tags if t in SAME_CAPEX]

    def _find(self, item: str, tags: list[str], period: Period, **which) -> Fact | None:
        return next((f for t in tags if (f := self.flows.find(item, t, period, **which))), None)

    def add_amount(self, item: str) -> None:
        for column in YEARS_BACK:
            tags = self._tags(item, column)
            found = {part: self._find(item, tags, p) for part, p in self._parts(column)}
            if not all(found.values()):
                if column == LTM and tags:
                    self._note(item, self._why_missing(item, found[MINUS]))
                continue
            if restated := self._mixed(item, tags, column, found):
                self.mixed.add((column, item))
                if column == LTM:
                    self._note(item, f"the company has since restated {restated}, so they cannot "
                                     "be combined")
                continue
            for part, fact in found.items():
                self._add(column, part, item, fact)

    def _why_missing(self, item: str, minus: Fact | None) -> str:
        if minus is None and not self.flows.any_tag(item, self.so_far.back(1)):
            return "no report shows it for the same months of last year with a tag the program knows"
        return "the interim reports do not show it in the same way as the annual report"

    # How much the last report of a period, or the last one by a day, differs from the first one or
    # from what was known on the day `since`
    def _change(self, item: str, tags: list[str], period: Period, since: date | None = None,
                by: date | None = None) -> float:
        first = self._find(item, tags, period, first=since is None, by=since)
        last = self._find(item, tags, period, by=by)
        if not first or not last or first.value == last.value:
            return 0.0
        return last.value / first.value - 1 if first.value else math.copysign(1.0, last.value)

    # How much months that no report had by the day `by` differ from what the months around them had
    # then. FedEx has a new fiscal year: June to September 2025 is only in a report that leaves out
    # its freight business, and June to August and to November in earlier ones with it.
    def _change_from_estimate(self, item: str, tags: list[str], months: Period, value: float,
                              by: date) -> float:
        known = {f.end: f.value for t in tags for f in self.flows.by_tag[t]
                 if _near(f.start, months.start) and f.filed_date <= by}
        before = max((end for end in known if end <= months.end), default=None)
        after = min((end for end in known if end > months.end), default=None)
        if self._find(item, tags, months, by=by) or not before or not after:
            return 0.0
        share = (months.end - before) / (after - before)
        estimate = known[before] + share * (known[after] - known[before])
        return 1 - estimate / value if value else 0.0

    # After a spin-off some parts are restated and others not yet. Says which, if that moves the
    # total too much.
    def _mixed(self, item: str, tags: list[str], column: str, found: dict) -> str | None:
        total = found[FULL_YEAR].value - found[MINUS].value + found[PLUS].value
        periods = dict(self._parts(column))
        year, minus, plus = (self._change(item, tags, period) for period in periods.values())

        def together(year: float, minus: float) -> bool:
            return year * minus > 0 and min(abs(year), abs(minus)) > MIXED

        def alike(one: float, other: float, amount: float) -> bool:
            return (one * other > 0 and 0.5 < one / other < 2
                    and abs((one - other) * amount) <= ALIKE * abs(total))

        if column != LTM:
            if together(year, minus) and (abs(plus) <= MIXED
                                          or alike(plus, year, found[PLUS].value)):
                return None
        else:
            # an amended annual report: the months must not have changed by more than the year
            of_months, of_year = (
                abs(found[p].value - self._find(item, tags, periods[p], first=True).value)
                for p in (MINUS, FULL_YEAR))
            if together(year, minus) and of_months <= of_year + MIXED * abs(total):
                return None
            # when the full year got the value it has now
            since = self._find(item, tags, periods[FULL_YEAR], first=True,
                               value=found[FULL_YEAR].value).filed_date
            if since <= found[MINUS].filed_date:
                year = 0.0  # a later report shows the months: they are on the new basis
            # months restated in or before the annual report are on the same basis as it. If
            # that report restated the year before by about as much, it is on the new basis already
            # (Johnson & Johnson, 2023, but not Honeywell, 2026, with one more spin-off after it)
            minus = min(minus, self._change(item, tags, periods[MINUS], since), key=abs)
            if alike(minus, self._change(item, tags, self.year.back(1), by=since),
                     found[MINUS].value):
                minus = 0.0
            if ITEMS[item][0] == "income":  # share buybacks, for one, are not even over the year
                minus = minus or self._change_from_estimate(item, tags, periods[MINUS],
                                                            found[MINUS].value, since)
        months = "last year's months, but not the full year"

        # the change as an amount: a figure restated to almost nothing has moved by its old value
        def moved(change: float, part: str) -> float:
            first = self._find(item, tags, periods[part], first=True)
            return abs(change) * max(abs(found[part].value), abs(first.value))

        effect, restated = max(
            (moved(minus, MINUS), months), (moved(plus, PLUS), months),
            (moved(year, FULL_YEAR), "the full year, but not last year's months"))
        return restated if effect > MIXED * abs(total) else None

    def add_per_share(self, item: str) -> None:
        for column in YEARS_BACK:
            tags = self._tags(item, column)
            found = self._per_share_parts(item, tags, column)
            if item == "dividends_per_share" and not all(fact for _, fact, _ in found):
                # Aflac's reports for months have the declared dividend only
                complete = (self._per_share_parts(item, [tag], column) for tag in ITEMS[item][1])
                found = next((x for x in complete if all(fact for _, fact, _ in x)), found)
            problem = self._per_share_problem(item, column, found)
            if problem:
                if column == LTM and (tags or problem == UNFIT) and item != "eps_basic":
                    self._note(item, problem)
            elif not (item.startswith("eps") and self._add_average_eps(item, column, found)):
                for part, fact, split in found:
                    self._add(column, part, item, fact, split)

    # The full year, the months to subtract and the months to add, each with the split since then
    def _per_share_parts(self, item: str, tags: list[str],
                         column: str) -> list[tuple[str, Fact | None, float | None]]:
        found = []
        for part, period in self._parts(column):
            fact, split = self._per_share(item, tags, period, self.so_far.end), 1.0
            # the year after's report, which has corrections, or its own
            for later in (period.back(-1), period):
                if fact is None and (fact := self._per_share(item, tags, period, later.end)):
                    split = self.splits.to_today(later)
            found.append((part, fact, split))
        return found

    def _per_share_problem(self, item: str, column: str, found: list[tuple]) -> str | None:
        if not all(fact for _, fact, _ in found):
            missing = [dict(self._parts(column))[part] for part, fact, _ in found if not fact]
            if item == "eps_diluted" and any(
                    self.flows.find("eps_unfit", UNFIT_EPS, period) for period in missing):
                return UNFIT
            return self._why_missing(item, found[1][1])
        if any(split is None for *_, split in found):
            return "it is not clear whether the shares have been split since the annual report"
        if item.startswith("eps") and (column, "net_income") in self.mixed:
            return "net income has been restated for some of the months only"
        if item.startswith("eps") and self._has_wrong_part(column, found):
            return UNFIT
        return None

    # An EPS that is far above net income / shares when the other two fit is a mistake. One that is
    # below it can be right, because of preferred dividends.
    def _has_wrong_part(self, column: str, found: list[tuple[str, Fact, float]]) -> bool:
        income = self._income(column)
        fits = wrong = 0
        for part, fact, _ in found:
            period = Period(fact.start, fact.end)
            shares = self.flows.any_tag("shares_diluted_avg", period,
                                        self.flows.report_end.get(fact.filing_id))
            if shares is None or shares.value <= 0 or part not in income:
                return False
            expected = income[part] / shares.value
            gap = fact.value - expected
            fits += abs(gap) <= max(0.05 * abs(expected), 0.01)
            wrong += gap > max(abs(expected), 0.05)
        return fits == 2 and wrong == 1

    def _income(self, column: str) -> dict[str, float]:
        return {r["part"]: r["value"] for r in self.rows
                if (r["period"], r["item"]) == (column, "net_income")}

    # Adds one EPS instead of its three parts, if their sum would be wrong
    def _add_average_eps(self, item: str, column: str, found: list[tuple[str, Fact, float]]) -> bool:
        year, minus, plus = (fact.value / split for _, fact, split in found)
        eps = year + (-minus + plus)
        average = eps + self._eps_error(column, found)
        if abs(average - eps) <= max(EPS_ROUNDING, EPS_ERROR * abs(average)):
            return False
        newest = found[2][1]
        self._add(column, NEWEST, item,
                  replace(newest, value=average, tag=f"{newest.tag} ({AVERAGE_EPS})"))
        if column == LTM and item != "eps_basic":
            self.notes.append(
                f"Diluted EPS ({average:.2f}) is {AVERAGE_EPS} of the twelve months. The number of "
                "shares has changed so much that the full year − last year's months + this year's "
                f"({eps:.2f}) would be wrong.".replace("(-", "(−"))
        return True

    # A dividend can be tagged for each quarter only (Bristol Myers): then their sum. EPS is not
    # the sum of its quarters.
    def _per_share(self, item: str, tags: list[str], period: Period, report: date) -> Fact | None:
        fact = self._find(item, tags, period, report=report)
        n = round((period.end - period.start) / QUARTER)
        if item != "dividends_per_share" or not 1 < n < 4:
            return fact
        ends = [period.end - i * QUARTER for i in range(n)]
        quarters, known = ([self._find(item, tags, Period(end - QUARTER, end), report=r)
                            for end in ends] for r in (report, None))

        def regular(found: list[Fact | None]) -> bool:
            return all(found) and all(
                0 < new.value <= RAISE * old.value for new, old in pairwise(found))

        # some reports have the dividend of the quarter as that of the months so far (Bristol
        # Myers, 2019), or the other way round (JPMorgan, 2019)
        if fact and not (regular(known) and fact.value == known[0].value):
            return fact
        if not regular(quarters):
            # Hubbell's report for nine months has only the last three. The other quarters are from
            # their own reports, which must have the same share basis.
            if (self.splits.since_annual != 1.0 or report - period.end > timedelta(days=380)
                    or not regular(known) or not regular(known[::-1])):
                return None
            quarters = known
        return replace(quarters[0], start=quarters[-1].start, value=sum(q.value for q in quarters))

    # The three parts of EPS are per different share counts, so their sum can be far from net
    # income / average shares. Figma, September 2026: -0.67 instead of -1.07.
    def _eps_error(self, column: str, found: list[tuple[str, Fact, float]]) -> float:
        income = self._income(column)
        apart = total = share_days = days = 0.0
        for sign, (part, fact, split) in zip((1, -1, 1), found):
            shares = self.flows.any_tag("shares_diluted_avg", Period(fact.start, fact.end),
                                        self.flows.report_end.get(fact.filing_id))
            if shares is None or shares.value <= 0 or part not in income:
                return 0.0
            count, length = shares.value * split, (fact.end - fact.start).days + 1
            apart += sign * income[part] / count
            total += sign * income[part]
            share_days += sign * count * length
            days += sign * length
        return total / (share_days / days) - apart if share_days > 0 else 0.0

    # The average count of the newest quarter, and of the same quarter in earlier years
    def add_share_counts(self) -> None:
        for column, back in YEARS_BACK.items():
            so_far = self.so_far.back(back)
            quarter = Period(so_far.end - timedelta(days=90), so_far.end)
            for period in (quarter, so_far):
                report = self.so_far.end if back <= 1 else so_far.end
                fact = self.flows.any_tag("shares_diluted_avg", period, report)
                split = 1.0 if back <= 1 else self.splits.to_today(so_far)
                if fact and split:
                    self._add(column, NEWEST, "shares_diluted_avg", fact, split)
                    break

    # From the start of the year to the end of a quarter
    def _dividend_total(self, tags: list[str], year: Period, quarters_left: int) -> float | None:
        fact = self._find("dividends_per_share", tags,
                          Period(year.start, year.end - quarters_left * QUARTER))
        return fact.value if fact else None

    # Few annual reports show the last quarter alone
    def _dividend(self, tags: list[str], year: Period, quarters_left: int) -> float | None:
        end = year.end - quarters_left * QUARTER
        if fact := self._find("dividends_per_share", tags, Period(end - QUARTER, end)):
            return fact.value
        total, before = (self._dividend_total(tags, year, quarters_left + i) for i in (0, 1))
        if total is None or before is None or total < before:  # less if the shares were split
            return None
        return total - before

    # Kept only if it can be the rate of a whole year. A much larger dividend than the one before
    # may be a special one, so a big raise counts from its second payment on (NVIDIA, 2026: 0.01,
    # 0.25 and 0.25).
    def add_quarter_dividend(self) -> None:
        tags = self._tags("dividends_per_share")
        quarter = Period(self.so_far.end - QUARTER, self.so_far.end)
        paid, so_far = (self._find("dividends_per_share", tags, period, report=self.so_far.end)
                        for period in (quarter, self.so_far))
        if not paid or not so_far or paid.value <= 0:
            return
        n = round((self.so_far.end - self.so_far.start) / QUARTER)  # quarters this year
        before = [*(self._dividend(tags, self.year, left) for left in range(3 - n, -1, -1)),
                  *(self._dividend(tags, self.so_far, left) for left in range(n - 1, 0, -1))]
        if 0 in before:
            return
        split = self.splits.since_annual
        if None not in before:
            # the quarter before, on the newest report's share basis
            previous, end = before[-1], self.so_far.end - QUARTER
            shown = self._find("dividends_per_share", tags, Period(end - QUARTER, end),
                               report=self.so_far.end)
            known = self._dividend_total(tags, self.so_far, 1)
            if n == 1:
                previous = previous / split if split else 0.0
            elif known and not shown:
                previous *= (so_far.value - paid.value) / known
            regular = paid.value <= RAISE * previous
        else:  # not every quarter is known: then the totals must be those of a quarterly dividend
            last_year = self._dividend_total(tags, self.year, 0) or 0.0
            regular = bool(split) and all(
                quarters / RAISE <= total / paid.value <= quarters * 1.01
                for total, quarters in ((last_year / split, 4), (so_far.value, n)))
        if regular:
            self._add(LTM, NEWEST, QUARTER_DIVIDEND, paid)

    # NVIDIA's annual report for 2026 has no tag for its securities of 51,951 million, but the
    # interim reports show them for the same day
    def add_year_end_securities(self, facts: list[Fact]) -> None:
        by_filing: dict[str, list[Fact]] = defaultdict(list)
        for f in facts:
            if f.form in EDGAR_INTERIM_FORMS and f.start is None and f.end == self.year.end:
                by_filing[f.filing_id].append(f)
        for kept in sorted(by_filing.values(), key=lambda kept: kept[0].filed_date, reverse=True):
            found = [r for r in annual_rows(kept, self.company_id, "edgar")
                     if r["item"] in SECURITIES and r["value"] > 0]
            if found:
                self.rows += [self._balance_row(r, YEAR_END) for r in found]
                return

    def _balance_row(self, r: dict, column: str, split: float = 1.0) -> dict:
        copied = ("item", "value", "unit", "source_tag", "period_end", "filing_id", "form",
                  "filed_date")
        return {"company_id": self.company_id, "period": column, "part": NEWEST,
                **{key: r[key] for key in copied}, "split": split, "period_start": None}

    # All from one report, as debt.py needs: the most complete one, not a short amendment
    def add_balance(self, facts: list[Fact], column: str) -> None:
        so_far = self.so_far.back(YEARS_BACK[column])
        by_filing: dict[str, list[Fact]] = defaultdict(list)
        for f in facts:
            own_end = self.flows.report_end.get(f.filing_id)
            if (f.form in EDGAR_INTERIM_FORMS and f.start is None and own_end
                    and _near(own_end, so_far.end)
                    and (_near(f.end, own_end, 0) or f.tag.startswith("dei:"))):
                by_filing[f.filing_id].append(f)
        reports = [annual_rows(kept, self.company_id, "edgar") for kept in by_filing.values()]
        reports = [rows for rows in reports if any(r["item"] == "total_assets" for r in rows)]
        if not reports:
            return
        best = max(reports, key=lambda rows: (len(rows), rows[0]["filed_date"]))
        split = self.splits.to_today(so_far)
        for r in best:
            if r["item"] == COMPANY_DEBT and r["source_tag"] in self.short_term_debt:
                r = {**r, "item": "short_term_borrowings"}
            if r["item"] != "shares_outstanding":
                self.rows.append(self._balance_row(r, column))
            elif split is not None:
                self.rows.append(self._balance_row(r, column, split))
