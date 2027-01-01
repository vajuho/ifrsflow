from __future__ import annotations

import re
from datetime import date
from functools import cache
from types import SimpleNamespace

import pytest
from conftest import chart_places, chart_ranges, edgar_fact
from openpyxl import load_workbook

from ifrsflow.assumptions import (
    DEFAULTS,
    Assumption,
    AssumptionFileError,
    load_assumptions,
    write_assumptions,
)
from ifrsflow.excel import export_company
from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
from ifrsflow.sheets.summary import _weak_start
from ifrsflow.storage import init_db, upsert_company, upsert_rows
from ifrsflow.xlformula import Evaluator

YEARS = range(2019, 2025)
M = 1e6
ASSUMED = {"bond_yield": Assumption(5.5, "test"), "growth_cap": Assumption(15, ""),
           "discount_rate": Assumption(9, ""), "long_term_growth": Assumption(2.5, "")}
# six years of a healthy company; millions, EPS in dollars
FLOWS = {
    "Revenues": [1000, 1050, 1100, 1150, 1200, 1300],
    "OperatingIncomeLoss": [200, 210, 220, 230, 240, 260],
    "DepreciationDepletionAndAmortization": [40] * 6,
    "InterestExpense": [10] * 6,
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
        [190, 200, 210, 220, 230, 250],
    "NetIncomeLoss": [100, 110, 120, 130, 140, 161.051],
    "NetCashProvidedByUsedInOperatingActivities": [200, 210, 220, 230, 240, 250],
    "PaymentsToAcquirePropertyPlantAndEquipment": [50] * 6,
    "PaymentsOfDividends": [30] * 6,
}
BALANCES = {
    "CashAndCashEquivalentsAtCarryingValue": [100] * 6, "AssetsCurrent": [500] * 6,
    "LiabilitiesCurrent": [400] * 6, "Assets": [2000] * 6, "StockholdersEquity": [1000] * 6,
    "LiabilitiesAndStockholdersEquity": [2000] * 6, "LongTermDebtNoncurrent": [300] * 6,
    "MarketableSecuritiesCurrent": None, "PreferredStockValue": None,  # only in some tests
    "TemporaryEquityCarryingAmountAttributableToParent": None,
    "AccountsReceivableNetCurrent": None, "ReceivablesNetCurrent": None, "Deposits": None,
}
EPS = [1.0, 1.1, 1.2, 1.3, 1.4, 1.61051]  # 10% a year over five years
SHARES = [100] * 6


# The Summary and DCF sheets of a company with the given figures; None leaves an item out
@pytest.fixture
def workbook(tmp_path):
    def make(price=20, years=YEARS, assumptions=ASSUMED, eps=EPS, shares=SHARES, split=None,
             restated=None, **changed):
        def facts(values, unit, scale, instant=False):
            return {"units": {unit: [
                edgar_fact(v * scale, f"{y}-12-31", f"0000000001-{y - 1999}-000001",
                           f"{y + 1}-02-01", start=None if instant else f"{y}-01-01")
                for y, v in zip(YEARS, values) if y in years and v is not None]}}
        tags = {t: facts(v, "USD", M) for t, v in {**FLOWS, **{
            k: v for k, v in changed.items() if k not in BALANCES}}.items() if v}
        tags |= {t: facts(v, "USD", M, instant=True)
                 for t, v in {**BALANCES, **{k: v for k, v in changed.items()
                                             if k in BALANCES}}.items() if v}
        tags["EarningsPerShareDiluted"] = facts(eps, "USD/shares", 1)
        if split:  # the last report shows the year before on the new share basis
            tags["EarningsPerShareDiluted"]["units"]["USD/shares"].append(edgar_fact(
                eps[-2] / split, "2023-12-31", "0000000001-25-000001", "2025-02-01",
                start="2023-01-01"))
        for y, revenue in (restated or {}).items():  # by the next year's report
            tags["Revenues"]["units"]["USD"].append(edgar_fact(
                revenue * M, f"{y}-12-31", f"0000000001-{y - 1998}-000001", f"{y + 2}-02-01",
                start=f"{y}-01-01"))
        tags["WeightedAverageNumberOfDilutedSharesOutstanding"] = facts(shares, "shares", M)
        con, company = init_db(":memory:"), Company("cik:1", "Test", cik="1")
        upsert_company(con, company)
        upsert_rows(con, normalize_edgar({"cik": 1, "facts": {"us-gaap": tags}}, "cik:1"))
        prices = None
        if price:
            prices = tmp_path / "p.csv"
            prices.write_text(f"fiscal_year,price,currency\nlatest,{price},USD\n")
        path = export_company(con, company, tmp_path / "t.xlsx", prices_csv=prices,
                              assumptions=assumptions)
        wb = load_workbook(path, data_only=True)
        make.summary = wb["Summary"]
        return Sheet(wb["Summary"]), Sheet(wb["DCF"]) if "DCF" in wb.sheetnames else None
    return make


class Sheet:
    def __init__(self, ws):
        self.list = [(r[0].value, [c.value for c in r[1:]]) for r in ws.iter_rows()
                     if r[0].value not in (None, "")]
        self.rows = dict(self.list)

    # The first row whose label starts so. ("Revenue", "Trends") looks below that heading.
    def __getitem__(self, key):
        start, heading = key if isinstance(key, tuple) else (key, None)
        labels = [str(label) for label, _ in self.list]
        first = labels.index(heading) if heading else 0
        return next(cells for label, cells in self.list[first:] if str(label).startswith(start))

    def has(self, text):
        return any(text in str(k) for k in self.rows)


BLANK = ("", None)


def test_graham_and_peg_by_hand(workbook):
    summary, _ = workbook()
    graham = 1.61051 * (8.5 + 2 * 10) * 4.4 / 5.5
    assert summary["Graham value"][0] == pytest.approx(graham)
    assert summary["PEG (Lynch)"][0] == pytest.approx(20 / 1.61051 / 10)
    assert summary.has("Growth used: 10% a year")
    assert not summary.has("vs. price")


def test_values_without_the_profit_from_outside_operations(workbook):
    summary, _ = workbook(OperatingIncomeLoss=[200, 210, 220, 230, 240, 125])  # before tax 250
    assert summary.has("50% of the profit is from outside operations, such as investment gains: P/E "
                       f"would be about {20 / 1.61051 * 2:.1f} without it.")


def test_current_securities_count_as_cash(workbook):
    plain, _ = workbook()
    summary, _ = workbook(MarketableSecuritiesCurrent=[150] * 6)
    assert summary["EV"][0] == plain["EV"][0] - 150
    assert summary["DCF value"][0] == pytest.approx(plain["DCF value"][0] + 1.5)
    assert summary["Net gearing"][0] == pytest.approx(0.2 - 0.15)
    assert summary["Net debt / EBITDA"][0] == pytest.approx(50 / 300)
    assert summary["Net debt", "Trends"][0] == 50
    for item in ("P/B", "Current ratio", "Quick ratio"):
        assert summary[item][0] == plain[item][0]


# ConocoPhillips 2021: 8,233 of the current assets of 16,050 has no known line
def test_net_debt_is_blank_when_the_securities_are_not_known(workbook):
    securities = [150] * 5 + [None]
    summary, _ = workbook(MarketableSecuritiesCurrent=securities)  # 400 of 500 has no line
    for item in ("EV", "EV/EBITDA", "DCF value", "Net gearing"):
        assert summary[item][0] in BLANK
    assert summary["Market cap"][0] == 2000
    assert summary.has("the amount of current securities is not known (EV, net gearing)")
    # all of the current assets have a line, so there are no securities
    for other in ({"AccountsReceivableNetCurrent": [400] * 6}, {"ReceivablesNetCurrent": [400] * 6}):
        summary, _ = workbook(MarketableSecuritiesCurrent=securities, **other)
        assert summary["EV"][0] == 2000 + 300 - 100
    # a company that never tags any has none
    summary, _ = workbook()
    assert summary["EV"][0] == 2000 + 300 - 100


def test_a_bank_has_no_net_debt_or_free_cash_flow(workbook):
    bank = {"Deposits": [1500] * 6, "AssetsCurrent": None, "LiabilitiesCurrent": None}
    summary, dcf = workbook(**bank)
    assert summary.list[2][0].startswith("This is a bank, an insurer or a broker: look at P/E")
    labels = {label for label, _ in summary.list}
    for item in ("EV", "EV/EBITDA", "FCF yield", "Net gearing", "Fair value estimates",
                 "Free cash flow", "Net debt", "Interest coverage"):
        assert item not in labels
    assert summary["P/E"][0] == pytest.approx(20 / 1.61051)
    assert [cells[2] for label, cells in summary.list if label == "Net income"][-1] == "OK"
    assert not summary.has("net gearing") and not summary.has("No fair value")
    assert dcf is None
    assert len(workbook.summary._charts) == 1
    # other companies can have deposits too
    summary, _ = workbook(Deposits=[15] * 6)
    assert summary["EV"][0] == 2000 + 300 - 100


# Six years: the growth is counted from the first one, and only a longer history has years before it
def test_a_warning_when_growth_starts_from_a_weak_year():
    def note(before, start):
        data = SimpleNamespace(
            years=list(range(2016, 2025)), newest=2024, ltm={}, get=lambda item, p: eps.get(p),
            values={"split_step": dict.fromkeys(range(2016, 2025), 1.0)})
        eps = {**dict.fromkeys(range(2016, 2025), before), 2019: start}
        return _weak_start(data)

    assert note(4, 0.5).startswith("EPS growth is counted from a weak year (0.50, the years before "
                                   "it 4.00)")
    assert note(4, 3) is None and note(-1, 0.5) is None and note(4, -1) is None


def test_a_warning_when_eps_is_far_above_its_past(workbook):
    text = "P/E, Graham and DCF assume that profits stay at the new level."
    assert not workbook()[0].has(text)
    summary, _ = workbook(eps=[1, 1, 1, 1, 1, 2.5])
    assert summary.has(f"EPS of 2.50 is 2.5 times its average of FY2019–2023 (1.00). {text}")
    summary, _ = workbook(eps=[1, -5, 1, 1, 1, 2.5])
    assert summary.has(f"EPS of 2.50 is positive, unlike its average of FY2019–2023 (−0.20). {text}")
    # 3.00 before a split into two is 1.50 now
    assert not workbook(eps=[2, 2, 2, 2, 3, 1.5], split=2)[0].has(text)


def test_preferred_stock_does_not_belong_to_the_common_shares(workbook):
    plain, plain_dcf = workbook(PreferredStockValue=[0] * 6)
    assert not plain_dcf.has("Preferred stock")
    summary, dcf = workbook(PreferredStockValue=[None] * 5 + [200])
    assert plain["P/B"][0] == pytest.approx(2000 / 1000)
    assert summary["P/B"][0] == pytest.approx(2000 / (1000 - 200))
    assert summary["EV"][0] == pytest.approx(plain["EV"][0] + 200)
    assert dcf["− Preferred stock"][1] == 200
    for value in ("DCF value", "DCF value, 3-year average"):  # 100 shares
        assert summary[value][0] == pytest.approx(plain[value][0] - 2)


# Lucid: investors can sell this stock back to the company, and it is not in the equity
def test_redeemable_stock_is_a_claim_on_the_business(workbook):
    plain, _ = workbook()
    summary, dcf = workbook(TemporaryEquityCarryingAmountAttributableToParent=[None] * 5 + [200])
    assert summary["EV"][0] == plain["EV"][0] + 200
    assert summary["P/B"][0] == plain["P/B"][0]
    assert dcf["− Redeemable stock"][1] == 200
    assert summary["DCF value"][0] == pytest.approx(plain["DCF value"][0] - 2)


# Excel may refuse a file with COUNT()
@pytest.mark.parametrize("years", [1, 2, 6])
def test_no_function_is_called_without_arguments(workbook, tmp_path, years):
    workbook(years=list(YEARS)[-years:])
    for ws in load_workbook(tmp_path / "t.xlsx"):
        for row in ws.iter_rows():
            for cell in row:
                assert not re.search(r"\b(?!TRUE|FALSE|TODAY|NOW|NA|PI)[A-Z]+\(\)", str(cell.value))


@pytest.mark.parametrize(("sold", "shown"), [(40, "a profit of 40"), (-40, "a loss of 40"), (5, "")])
def test_profit_of_a_business_that_was_sold(workbook, sold, shown):
    summary, _ = workbook(IncomeLossFromDiscontinuedOperationsNetOfTax=[0] * 5 + [sold])
    note = f"Net income of FY2024 includes {shown or 'a'}"
    assert summary.has(note) == bool(shown)


def test_dcf_with_the_average_cash_flow(workbook):
    # an exceptional last year: free cash flow of 170, 180, 190, then 400
    summary, dcf = workbook(NetCashProvidedByUsedInOperatingActivities=[200, 210, 220, 230, 240, 450])
    average = (180 + 190 + 400) / 3
    business = dcf["Value of the business"][1]
    expected = (business * average / 400 - (300 - 100)) / 100
    assert summary["DCF value, 3-year average"][0] == pytest.approx(expected)
    assert summary["DCF value, 3-year average"][0] < summary["DCF value"][0]


@pytest.mark.parametrize(("source", "text"), [
    ("Aaa 2000-01-01", "(2000-01-01). Look up the newest one"), ("own", "(date not known). Look up"),
    ("Aaa 2999-01-01", "(2999-01-01). The date is in the future"),
])
def test_an_old_bond_yield_is_pointed_out(workbook, source, text):
    summary, _ = workbook(assumptions={**ASSUMED, "bond_yield": Assumption(5.5, source)})
    assert summary.has(f"Bond yield: 5.5% {text}")
    fresh = Assumption(5.5, f"Aaa {date.today()}")
    assert not workbook(assumptions={**ASSUMED, "bond_yield": fresh})[0].has("Bond yield")


def test_dcf_by_hand(workbook):
    summary, dcf = workbook()
    # growth 10% for five years, then 8.5, 7, 5.5, 4 and 2.5%
    cash, value = 200.0, 0.0
    for year, growth in enumerate([.1] * 5 + [.085, .07, .055, .04, .025], start=1):
        cash *= 1 + growth
        value += cash / 1.09 ** year
    value += cash * 1.025 / (0.09 - 0.025) / 1.09 ** 10
    per_share = (value - (300 - 100)) / 100
    assert summary["DCF value"][0] == pytest.approx(per_share)
    assert dcf["Value of the business"][1] == pytest.approx(value)


def test_growth_is_capped_but_not_for_peg(workbook):
    eps = [1, 2, 3, 4, 5, 32]  # doubles every year
    summary, _ = workbook(eps=eps)
    assert summary["Graham value"][0] == pytest.approx(32 * (8.5 + 2 * 15) * 4.4 / 5.5)
    assert summary["PEG (Lynch)"][0] == pytest.approx(20 / 32 / 100)
    assert summary.has("Growth capped: EPS grew 100% a year, Graham and DCF use 15%")


@pytest.mark.parametrize("growth,shown", [(1.03, True), (1.019, False), (1.0, False)])
def test_peg_needs_growth_of_two_percent(workbook, growth, shown):
    summary, _ = workbook(eps=[growth ** year for year in range(6)])
    peg = summary["PEG (Lynch)"][0]
    if shown:
        assert peg == pytest.approx(20 / growth ** 5 / (growth * 100 - 100))
    else:
        assert peg in BLANK
    assert summary.has("EPS grows less than 2% a year (PEG)") == (growth == 1.019)
    assert summary["Graham value"][0] > 0


def test_estimates_say_why_they_are_blank(workbook):
    summary, _ = workbook(years=range(2021, 2025))
    assert not summary.has("Fair value estimates")
    assert summary.has("No fair value estimates, which need 5 years of EPS growth: no EPS from 5 years "
                       "ago.")

    summary, _ = workbook(NetCashProvidedByUsedInOperatingActivities=[40] * 6)
    assert summary["DCF value"][0] in BLANK and summary["Graham value"][0] > 0
    assert summary.has("free cash flow ≤ 0 (DCF)")

    summary, _ = workbook(LongTermDebtNoncurrent=[90_000] * 6, Assets=[100_000] * 6,
                          LiabilitiesAndStockholdersEquity=[100_000] * 6)
    assert summary["DCF value"][0] in BLANK
    assert summary.has("net debt is larger than the value of the business")

    summary, _ = workbook(eps=[32, 16, 8, 4, 2, 1])  # halves every year
    assert not summary.has("Fair value estimates")
    assert summary.has("EPS is not growing (PEG); EPS falls too fast")


def test_values_do_not_need_a_price(workbook):
    summary, _ = workbook(price=None)
    assert summary["Graham value"][0] > 0 and summary["DCF value"][0] > 0


def test_trends(workbook):
    summary, _ = workbook()
    latest, one, five, trend = summary["Revenue", "Trends"][:4]
    assert (latest, trend) == (1300, "Improving")
    assert one == pytest.approx(1300 / 1200 - 1) and five == pytest.approx(0.3)
    margin = summary["Operating margin", "Trends"]
    assert margin[2] == pytest.approx(0) and margin[3] == "Stable"
    assert summary["Net debt", "Trends"][3] == "Stable"

    # for debt and shares, more is worse
    summary, _ = workbook(shares=[100, 100, 100, 100, 100, 110],
                          LongTermDebtNoncurrent=[300, 300, 300, 300, 300, 500])
    assert summary["Diluted shares", "Trends"][3] == "Weakening"
    assert summary["Net debt", "Trends"][2:4] == [200, "Weakening"]


@pytest.mark.parametrize(("restated", "warned"), [
    ({2021: 900}, "FY2021 −18%"),             # a business was sold, and 2019 still includes it
    ({2019: 820, 2020: 860}, None),           # 2019 is on the new basis too
    ({2019: 820}, None), ({2021: 1090}, None), ({}, None),
])
def test_a_break_in_the_five_year_trend(workbook, restated, warned):
    summary, _ = workbook(restated=restated)
    assert summary.has("The 5-year changes are not comparable") == bool(warned)
    assert not warned or summary.has(f"revenue was later restated ({warned})")


def test_trend_uses_one_year_without_five(workbook):
    summary, _ = workbook(years=range(2023, 2025))
    assert summary["Revenue", "Trends"][2] in BLANK
    assert summary["Revenue", "Trends"][3] == "Improving"
    summary, _ = workbook(years=[2024])
    assert summary["Revenue", "Trends"][3] == "No comparison"


CHECKS = ["Revenue growth", "Operating margin vs", "Net income", "Free cash flow / net income",
          "Profit from outside operations", "Net debt / EBITDA", "Interest coverage",
          "Current ratio", "Share count growth", "Dividends / free cash flow"]


def flags(summary):
    start = [label for label, _ in summary.list].index("Red flags")
    checks = dict(summary.list[start + 1:])
    return {name: cells[2] for name in CHECKS for label, cells in checks.items()
            if label.startswith(name)}


def test_a_healthy_company_has_no_flags(workbook):
    assert set(flags(workbook()[0]).values()) == {"OK"}


@pytest.mark.parametrize(("check", "changed"), [
    ("Revenue growth", {"Revenues": [1000, 1050, 1100, 1150, 1200, 1190]}),
    ("Operating margin vs", {"OperatingIncomeLoss": [200, 210, 220, 230, 240, 230]}),
    ("Net income", {"NetIncomeLoss": [100, 110, 120, 130, 140, -1]}),
    ("Free cash flow / net income", {"NetIncomeLoss": [100, 110, 120, 130, 140, 260]}),
    ("Net debt / EBITDA", {"LongTermDebtNoncurrent": [300, 300, 300, 300, 300, 1100],
                           "StockholdersEquity": [500] * 6}),
    ("Interest coverage", {"InterestExpense": [10, 10, 10, 10, 10, 90]}),
    ("Current ratio", {"LiabilitiesCurrent": [400, 400, 400, 400, 400, 501]}),
    ("Share count growth", {"shares": [100, 100, 100, 100, 100, 103]}),
    ("Dividends / free cash flow", {"PaymentsOfDividends": [30, 30, 30, 30, 30, 201]}),
])
def test_each_flag_is_raised_alone(workbook, check, changed):
    result = flags(workbook(**changed)[0])
    assert [name for name, status in result.items() if status == "FLAG"] == [check]


def test_missing_figures_are_not_a_pass(workbook):
    summary, _ = workbook(InterestExpense=None, PaymentsOfDividends=None)
    result = flags(summary)
    assert result["Interest coverage"] == "No data"
    assert "Dividends / free cash flow" not in result  # pays none
    assert summary["Dividend yield"][0] == "none reported"
    assert summary.has("No data = this check could not be done. Checks that do not apply")


def test_flags_when_the_ratio_cannot_be_divided(workbook):
    # losses leave the ratios blank, which must not hide the problem
    summary, _ = workbook(OperatingIncomeLoss=[-90] * 6, NetIncomeLoss=[-100] * 6,
                          NetCashProvidedByUsedInOperatingActivities=[-10] * 6)
    result = flags(summary)
    for check in ("Net income", "Free cash flow / net income", "Net debt / EBITDA",
                  "Interest coverage", "Dividends / free cash flow"):
        assert result[check] == "FLAG", check


def test_a_share_split_is_not_dilution(workbook):
    after_split = {"shares": [100, 100, 100, 100, 100, 200],
                   "eps": [1.0, 1.1, 1.2, 1.3, 1.4, 1.61051 / 2]}
    summary, _ = workbook(split=2, **after_split)
    assert flags(summary)["Share count growth"] == "OK"
    assert summary["Diluted EPS"][0] == pytest.approx(1.61051 / 2)
    assert summary.has("Growth used: 10% a year")
    summary, _ = workbook(**after_split)  # twice the shares and no split: dilution
    assert flags(summary)["Share count growth"] == "FLAG"


REVENUE, FAIR, MARGINS, CASH_FLOW = (
    "Revenue and net income (USD m)", "Share price and fair value (USD)", "Margins (% of revenue)",
    "Net income and free cash flow (USD m)")


def row_of(sheet, label):
    return next(r[0].row for r in sheet.iter_rows() if r[0].value == label)


def test_the_four_charts(workbook):
    workbook(CostOfRevenue=[600] * 6)
    charts, first = chart_ranges(workbook.summary), row_of(workbook.summary, "Graham value") - 1
    assert workbook.summary.cell(first, 1).value == "Share price"
    assert set(charts) == {REVENUE, FAIR, MARGINS, CASH_FLOW}
    assert charts[FAIR] == [f"Summary!B{first}:B{first + 3}"]
    assert charts[MARGINS] == ["Ratios!C6:H6", "Ratios!C8:H8", "Ratios!C9:H9"]


def test_a_chart_starts_from_the_first_year_with_all_figures(workbook):
    # an empty result of a formula would be drawn as zero
    workbook(PaymentsToAcquirePropertyPlantAndEquipment=[50, 50, None, 50, 50, 50],
             CostOfRevenue=[None, 600, 600, 600, 600, 600])
    charts = chart_ranges(workbook.summary)
    assert charts[CASH_FLOW] == ["Income statement!F14:H14", "Cash flow!F7:H7"]
    assert charts[MARGINS][0] == "Ratios!D6:H6" and charts[MARGINS][2] == "Ratios!D9:H9"
    assert charts[REVENUE][0] == "Income statement!C5:H5"


def test_an_old_margin_does_not_shorten_the_chart(workbook):
    # the cost of revenue is no longer reported
    workbook(CostOfRevenue=[600, 600, 600, 600, 600, None], OperatingIncomeLoss=None)
    assert chart_ranges(workbook.summary)[MARGINS] == ["Ratios!C9:H9"]


def test_charts_without_their_figures_are_left_out(workbook):
    workbook(PaymentsToAcquirePropertyPlantAndEquipment=None)  # no free cash flow
    assert chart_ranges(workbook.summary).keys() == {REVENUE, FAIR, MARGINS}
    workbook(years=[2024])  # one year is no development, and there is no growth
    assert not workbook.summary._charts


def test_a_blank_estimate_is_not_drawn_as_zero(workbook):
    workbook(eps=[2.0, 1.8, 1.6, 1.4, 1.3, 1.2])  # falls too fast for the Graham formula
    first = row_of(workbook.summary, "Graham value") - 1
    assert chart_ranges(workbook.summary)[FAIR] == [
        f"(Summary!B{first},Summary!B{first + 2},Summary!B{first + 3})"]


def test_charts_stand_beside_their_figures(workbook):
    workbook()
    sheet, places = workbook.summary, chart_places(workbook.summary)
    for title, first, last in ((REVENUE, "Revenue", "Quick ratio"), (MARGINS, "Price date", "FCF yield"),
                               (FAIR, "Graham value", "PEG (Lynch): P/E / growth")):
        header = row_of(sheet, first) - (2 if title == FAIR else 1)
        # not over the notes below the block, which run across the columns
        assert places[title][:2] == (header, 3) and places[title][2] <= row_of(sheet, last), title
    assert places[CASH_FLOW][0] > row_of(sheet, "Dividends / free cash flow") + 1  # and its note
    last = sheet._charts[-1].anchor  # the full width
    assert last._from.col == 0 and last.to.col >= 5

    workbook(price=None)  # no chart of the share price; the others stay
    assert chart_places(workbook.summary).keys() == {REVENUE, MARGINS, CASH_FLOW}


def test_the_summary_has_no_gaps(workbook):
    for made in ({}, {"price": None}, {"OperatingIncomeLoss": None}, {"InterestExpense": None},
                 {"MarketableSecuritiesCurrent": [1] * 6}, {"MarketableSecuritiesCurrent": [150] * 6},
                 {"years": range(2021, 2025)}, {"eps": [32, 16, 8, 4, 2, 1]},
                 {"OperatingIncomeLoss": [200, 210, 220, 230, 240, 125]}):
        workbook(**made)
        sheet = workbook.summary
        end = row_of(sheet, "Red flags")
        blank = [r for r in range(1, end) if not any(c.value for c in sheet[r])]
        assert not [r for r in blank if r + 1 in blank], made
        titles = ["Valuation (latest)", "Trends", "Red flags"]
        if not {"years", "eps"} & set(made):
            titles.append("Fair value estimates")
        for title in titles:
            assert row_of(sheet, title) - 1 in blank, (made, title)


# The lines that are blank now are formulas, which a price typed in Excel fills
def test_a_price_typed_in_later_brings_its_warnings(workbook, tmp_path):
    workbook(price=None)
    wb = load_workbook(tmp_path / "t.xlsx")
    market = wb["Market data"]
    row = next(r[0].row for r in market.iter_rows() if r[0].value == "Latest")
    market.cell(row, 3).value, market.cell(row, 6).value = 20, date(2020, 1, 1)

    @cache
    def get(sheet, r, c):
        value = wb[sheet].cell(r, c).value
        if isinstance(value, str) and value.startswith("="):
            return Evaluator(get).evaluate(value, sheet)
        return value.date() if hasattr(value, "date") else value

    texts = [str(get("Summary", r, 1)) for r in range(20, 60)]
    assert any(t.startswith("Old share price: ") for t in texts)
    assert not any("No latest share price" in t for t in texts)


@pytest.mark.parametrize(("revenue", "trend"), [
    ([1000, 1050, 1100, 1150, 1200, 1300], "Improving"),
    ([1000, 1050, 1100, 1150, 2000, 1300], "Mixed"),     # up in five years, down in the last one
    ([1300, 1250, 1100, 1000, 1000, 1100], "Mixed"),     # the other way round
    ([1000, 1050, 1100, 1150, 1600, 1010], "Mixed"),     # the same as before, but a bad last year
    ([1000, 1050, 1100, 1150, 900, 1010], "Stable"),     # a good last year does not decide
    ([1300, 1250, 1200, 1150, 1010, 1000], "Weakening"),
])
def test_the_last_year_can_contradict_the_five(workbook, revenue, trend):
    summary, _ = workbook(Revenues=revenue)
    assert summary["Revenue", "Trends"][3] == trend


@pytest.mark.parametrize(("made", "reason"), [
    ({"years": range(2021, 2025)}, "no EPS from 5 years ago"),
    ({"eps": [-1.0, 1.1, 1.2, 1.3, 1.4, 1.5]}, "it made no profit 5 years ago"),
    ({"eps": [1.0, 1.1, 1.2, 1.3, 1.4, -1.5]}, "the company makes no profit"),
])
def test_why_there_is_no_growth(workbook, made, reason):
    summary, _ = workbook(**made)
    assert summary.has(f"No fair value estimates, which need 5 years of EPS growth: {reason}.")


def test_growth_over_a_restatement_is_marked(workbook):
    summary, _ = workbook(restated={2021: 900})
    assert summary.has("Growth used: 10% a year (5-year EPS growth, not comparable: see the warning "
                       "under Trends).")


def test_assumptions_file(tmp_path):
    path = tmp_path / "assumptions.csv"
    write_assumptions(path)
    assert load_assumptions(path) == DEFAULTS
    # as saved by Excel in a Finnish locale; an empty value keeps the starting value
    path.write_text("assumption;value_percent;source\nbond_yield;5,25;own\ndiscount_rate;10%;\n"
                    "growth_cap;;\n")
    loaded = load_assumptions(path)
    assert loaded["bond_yield"] == Assumption(5.25, "own")
    assert loaded["discount_rate"].percent == 10
    assert loaded["growth_cap"] == DEFAULTS["growth_cap"]


@pytest.mark.parametrize(("line", "message"), [
    ("discount_rate,0.09,", "in per cent"), ("bond_yield,abc,", "not a number"),
    ("bondyield,5,", "unknown assumption"), ("discount_rate,2,", "above long_term_growth"),
])
def test_assumptions_file_errors(tmp_path, line, message):
    path = tmp_path / "assumptions.csv"
    path.write_text(f"assumption,value_percent,source\n{line}\n")
    with pytest.raises(AssumptionFileError, match=message):
        load_assumptions(path)


@pytest.mark.parametrize(("cash_flow", "text"), [
    (250, "The estimates rest on past growth"),
    (900, "The estimates range from "),
])
def test_estimates_far_apart_are_not_to_be_trusted(workbook, cash_flow, text):
    summary, _ = workbook(
        NetCashProvidedByUsedInOperatingActivities=[200, 210, 220, 230, 240, cash_flow])
    values = [summary[item][0] for item in ("Graham value", "DCF value", "DCF value, 3-year")]
    assert (max(values) > 1.5 * min(values)) == ("range" in text)
    assert summary.has(text) and summary.has("such as the discount rate (DCF sheet).")
    assert summary.has("trust none of them much") == ("range" in text)


def test_changes_that_mislead_as_a_percentage(workbook):
    summary, _ = workbook(Revenues=[1, 1050, 1100, 1150, 1200, 1300],
                          eps=[1.0, 1.1, 1.2, 1.3, -1.4, 1.5],
                          NetCashProvidedByUsedInOperatingActivities=[20, 210, 220, 230, 30, 40])
    assert summary["Revenue", "Trends"][2:4] == ["> 1000%", "Improving"]
    assert summary["Operating margin", "Trends"][2:4] == ["< -100 pp", "Weakening"]
    assert summary["Diluted EPS", "Trends"][1:4] == ["turned to profit", pytest.approx(0.5),
                                                     "Improving"]
    assert summary["Free cash flow", "Trends"][1:4] == ["still negative", "still negative",
                                                         "Not comparable (negative)"]
    summary, _ = workbook(eps=[-1.0, 1.1, 1.2, 1.3, 1.4, -1.5])
    assert summary["Diluted EPS", "Trends"][1:4] == ["turned to loss", "still a loss", "Weakening"]
    assert summary["P/E"][0] == "loss"


def test_the_margins_chart_leaves_out_the_first_deep_losses(workbook):
    workbook(OperatingIncomeLoss=[-9000, -5000, 220, 230, 240, 260])
    title = "Margins (% of revenue)"
    assert chart_ranges(workbook.summary)[title][0].endswith("!E8:H8")  # 2021-2024
    workbook()
    assert chart_ranges(workbook.summary)[title][0].endswith("!C8:H8")


def test_a_price_in_the_wrong_unit_is_pointed_out(workbook, caplog):
    summary, _ = workbook(price=2000)
    assert summary.has(f"Check the share price: P/E is {2000 / 1.61051:.2f}. Is the decimal point")
    assert "Check the share price" in caplog.text
    assert not workbook(price=20)[0].has("Check the share price")
    assert workbook(price=0.2)[0].has("Check the share price")
