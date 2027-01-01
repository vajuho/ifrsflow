from __future__ import annotations

from datetime import date

import pytest
from test_data_gaps import load
from test_ltm import M, fact, nine_months_and_years, payload

from ifrsflow.company_data import CompanyData, _check_operating_income
from ifrsflow.debt import LEASE_ITEMS
from ifrsflow.facts import Fact, check_revenue
from ifrsflow.ltm import FULL_YEAR, LTM, last_twelve_months
from ifrsflow.validate import wrong_scale


# Balances in the reports of 2023 (K23) and September 2024 (Q24), in millions
def with_balances(data=None, **tags):
    data = data or payload()
    for tag, (year_end, newest) in tags.items():
        facts = [fact(value * M, None, end, report)
                 for value, end, report in ((year_end, "2023-12-31", "K23"),
                                            (newest, "2024-09-30", "Q24")) if value is not None]
        data["facts"]["us-gaap"][tag] = {"units": {"USD": facts}}
    return data


def leases(data, period=LTM):
    return sum(data.debt[period].components.get(item, 0.0) for item in LEASE_ITEMS) / M


# Walmart's debt is 300 and 500 here, and its principal is known at the end of 2023 only
def test_finance_leases_outside_the_debt_are_added():
    data = load(with_balances(FinanceLeaseLiabilityNoncurrent=(60, 70),
                              FinanceLeaseLiabilityCurrent=(6, 7),
                              DebtInstrumentCarryingAmount=(301, None)))
    assert (leases(data, 2023), leases(data)) == (66, 77)
    assert not any("Finance leases" in n for n in data.notes)


@pytest.mark.parametrize("evidence", [
    {},                                                           # nothing shows it
    {"DebtInstrumentCarryingAmount": (280, None)},                # the debt has something else in it
    {"LongTermDebtAndCapitalLeaseObligations": (300, None),       # Casey's
     "DebtInstrumentCarryingAmount": (301, None)},
    {"LongTermDebtCurrent": (6, 90), "DebtInstrumentCarryingAmount": (320, None)},  # Woodward
    {"LongTermDebtAndCapitalLeaseObligations": (300, None),       # Alphabet changed its way
     "DebtInstrumentCarryingAmount": (None, 501)},
])
def test_finance_leases_that_may_be_in_the_debt_are_only_noted(evidence):
    data = load(with_balances(FinanceLeaseLiabilityNoncurrent=(60, 70),
                              FinanceLeaseLiabilityCurrent=(6, 7), **evidence))
    assert leases(data, 2023) == 0
    assert "Debt FY2023: Finance leases of 66.0 million are not added" in "".join(data.notes)
    assert leases(data) == (77 if (None, 501) in evidence.values() else 0)


def test_finance_leases_that_only_the_annual_report_tags():
    data = load(with_balances(FinanceLeaseLiability=(66, None),
                              DebtInstrumentCarryingAmount=(301, None)))
    assert leases(data, 2023) == 66
    assert "They were 66 million at the end of FY2023" in "".join(data.notes)


def test_finance_leases_alone_are_not_the_debt():
    data = with_balances(FinanceLeaseLiability=(66, 70))
    del data["facts"]["us-gaap"]["LongTermDebtNoncurrent"]
    assert load(data).debt == {}


# TSMC's current financial assets by the way they are measured
@pytest.mark.parametrize(("trade_receivables", "shown"), [(300, 270), (500, 30)])
def test_financial_assets_on_three_lines(trade_receivables, shown):
    lines = {"CurrentAssets": 900, "CashAndCashEquivalents": 250, "Inventories": 80,
             "CurrentTradeReceivables": trade_receivables,
             "CurrentFinancialAssetsAtFairValueThroughProfitOrLoss": 30,
             "CurrentFinancialAssetsAtFairValueThroughOtherComprehensiveIncome": 140,
             "CurrentFinancialAssetsMeasuredAtFairValueThroughOtherComprehensiveIncome": 140,
             "CurrentFinancialAssetsAtAmortisedCost": 100}
    data = payload()
    data["facts"]["ifrs-full"] = {tag: {"units": {"USD": [
        fact(value * M, None, "2023-12-31", "K23")]}} for tag, value in lines.items()}
    assert load(data).get("deposits", 2023) == shown


# Honeywell: the profit of its segments as operating income (220 a year here, before tax 120)
@pytest.mark.parametrize(("pretax", "other", "shown"), [
    (120, 0, False),
    (120, -80, True),   # a loss explains it
    (205, 0, True),
])
def test_operating_income_that_does_not_fit_the_profit_before_tax(pretax, other, shown):
    data = payload(IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=(
        pretax - 20, pretax, 90, 100, 150))
    data["facts"]["us-gaap"]["OtherNonoperatingIncomeExpense"] = {"units": {
        "USD": nine_months_and_years((other, other, 0, 0, 0), M)}}
    data = load(data)
    assert (data.get("operating_income", LTM) is not None) == shown
    assert any("probably the profit of the segments" in n for n in data.notes) != shown


# Agnico Eagle, and Petrobras with its exchange losses in some years
@pytest.mark.parametrize("last_pretax,shown", [(1115, False), (2689, True)])
def test_the_operating_income_of_an_ifrs_company_is_checked_too(last_pretax, shown):
    data = CompanyData([2022, 2023, 2024], {}, {}, "USD", [], us_gaap=False)
    for fy in data.years:
        data.set("operating_income", fy, 2772)
        data.set("pretax_income", fy, last_pretax if fy == 2024 else 1115)
        data.set("interest_expense", fy, 83)
    _check_operating_income(data)
    assert ("operating_income" in data.values) == shown


def with_preferred_dividends(**stock):
    data = with_balances(**stock)
    data["facts"]["us-gaap"]["PaymentsOfDividendsPreferredStockAndPreferenceStock"] = {
        "units": {"USD": nine_months_and_years((8, 8, 6, 6, 6), M)}}
    return load(data)


# American Homes 4 Rent tags the par value, 0.1 million, and PNC nothing at all
def test_preferred_stock_that_is_not_tagged():
    data = with_preferred_dividends(PreferredStockValue=(0.1, 0.1))
    assert data.preferred_unknown
    data = with_preferred_dividends(PreferredStockValue=(0.1, 0.1),
                                    PreferredStockLiquidationPreferenceValue=(130, 130))
    assert (data.get("preferred_stock", LTM), data.preferred_unknown) == (130, False)
    assert not with_preferred_dividends(PreferredStockValue=(100, 100)).preferred_unknown
    # Venture Global: stock of a subsidiary
    assert not with_preferred_dividends(MinorityInterest=(150, 150)).preferred_unknown


def shares_of(*counts):
    return dict(zip(range(2016, 2016 + len(counts)), counts))


@pytest.mark.parametrize(("by_year", "both_sides", "wrong"), [
    (shares_of(1689, 1.689, 1689, 1690), False, [2017]),      # Telefônica Brasil
    (shares_of(1689, 1690, 1690, 0.00169), False, [2019]),
    (shares_of(263, 263_000, 263_000, 263, 278), False, [2017, 2018]),  # SQM
    (shares_of(1, 900, 1000), True, []),                      # a young company
    (shares_of(100, 0.1, 100, 110), True, [2017]),
    (shares_of(100, 5, 100, 110), True, []),
])
def test_figures_in_the_wrong_scale(by_year, both_sides, wrong):
    assert wrong_scale(by_year, both_sides) == wrong


@pytest.mark.parametrize(("changed", "doubt"), [
    ({}, None),
    ({"InterestExpense": (10, 10, 7, 7, 90)}, "Interest of 93 million is a lot for a debt of 500"),
    # the common stock gets less than the net income (Lucid, APi Group)
    ({"NetIncomeLoss": (100, 150, 75, 90, 150)}, "EPS × shares is 120 million in FY2023"),
])
def test_figures_that_do_not_fit_each_other(changed, doubt):
    found = load(payload(**changed)).doubts
    assert [d[:len(doubt)] for d in found] == [doubt] if doubt else found == []


def test_a_balance_sheet_that_does_not_add_up():
    data = load(with_balances(Liabilities=(1100, 1200)))
    assert data.doubts[0].startswith("Assets of LTM 9/2024 (2,500 million) are not liabilities")
    data = with_balances(Liabilities=(1100, 1200),
                         TemporaryEquityCarryingAmountAttributableToParent=(0, 100))
    assert not load(data).doubts


def test_a_larger_debt_is_tagged():
    assert "a debt of 600 million" in load(
        with_balances(DebtInstrumentCarryingAmount=(300, 600))).doubts[0]
    assert not load(with_balances(DebtInstrumentCarryingAmount=(300, 510))).doubts


# Tesla: LongTermDebt is without the current portion, as the principal shows
@pytest.mark.parametrize(("principal", "total"), [(605, 600), (505, 500), (None, 500)])
def test_long_term_debt_without_its_current_portion(principal, total):
    data = payload()
    del data["facts"]["us-gaap"]["LongTermDebtNoncurrent"]
    data = load(with_balances(data, LongTermDebt=(300, 500), DebtCurrent=(100, 100),
                              DebtInstrumentCarryingAmount=(None, principal)))
    assert sum(data.debt[LTM].components.values()) == total * M


@pytest.mark.parametrize(("tags", "total"), [
    ({"ConvertibleDebtNoncurrent": 400, "ConvertibleDebtCurrent": 50}, 450),      # Unity
    ({"DebtAndCapitalLeaseObligations": 700, "LongTermDebt": 200, "SeniorNotes": 500}, 700),
    ({"LongTermDebtNoncurrent": 450, "NotesPayableCurrent": 60,                   # Waters
      "DebtAndCapitalLeaseObligations": 510}, 510),
    ({"LongTermDebt": 400, "NotesPayable": 400, "LineOfCredit": 110}, None),      # Realty Income
])
def test_debt_under_other_tags(tags, total):
    data = payload()
    del data["facts"]["us-gaap"]["LongTermDebtNoncurrent"]
    debt = load(with_balances(data, **{tag: (x, x) for tag, x in tags.items()})).debt[LTM]
    assert (None if debt.problem else sum(debt.components.values()) / M) == total


@pytest.mark.parametrize(("tags", "item", "value"), [
    # Comfort Systems: a note on depreciation alone, NetApp: a total of a part
    ({"DepreciationDepletionAndAmortization": (40, 40, 30, 30, 36), "Depreciation":
      (40, 40, 30, 30, 36), "AmortizationOfIntangibleAssets": (50, 50, 38, 38, 45)},
     "depreciation_amortization", 103),
    ({"DepreciationAndAmortization": (60, 60, 45, 45, 50)}, "depreciation_amortization", 65),
    # Cummins and Booking
    ({"NetIncomeLoss": None, "ProfitLoss": (110, 130, 80, 95, 160),
      "NetIncomeLossAttributableToNoncontrollingInterest": (10, 10, 5, 5, 10)}, "net_income", 180),
    ({"NetIncomeLoss": None, "NetIncomeLossAvailableToCommonStockholdersBasic":
      (100, 120, 75, 90, 150)}, "net_income", 180),
    # NetApp: revenue of one segment
    ({"Revenues": (900, 1000, 670, 720, 900), "GrossProfit": (600, 700, 440, 500, 650),
      "CostOfRevenue": (400, 400, 300, 300, 350),
      "RevenueFromContractWithCustomerExcludingAssessedTax": (1000, 1100, 740, 800, 1000)},
     "revenue", 1300),
    # Western Midstream, and a real estate company
    ({"PaymentsToAcquirePropertyPlantAndEquipment": None,
      "PaymentsForCapitalImprovements": (50, 50, 35, 35, 45)}, "capex", 60),
    ({"PaymentsToAcquirePropertyPlantAndEquipment": None, "PaymentsForCapitalImprovements":
      (50, 50, 35, 35, 45), "PaymentsToAcquireRealEstate": (9, 9, 9, 9, 9)}, "capex", None),
])
def test_figures_under_other_tags(tags, item, value):
    assert load(payload(**tags)).get(item, LTM) == value


# Novartis and Sanofi
@pytest.mark.parametrize(("sales", "shown"), [(980, 980), (700, None)])
def test_sales_of_goods_as_revenue(sales, shown):
    facts = [Fact("a", "20-F", date(2025, 2, 1), f"ifrs-full:{tag}", date(2024, 1, 1),
                  date(2024, 12, 31), value, "USD")
             for tag, value in (("RevenueFromSaleOfGoods", sales), ("GrossProfit", 700),
                                ("CostOfSales", -300))]
    found = [f.value for f in check_revenue(facts) if f.tag == "ifrs-full:RevenueFromSaleOfGoods"]
    assert found == ([shown] if shown else [])


# WESCO's annual report has the dividend of each quarter, but not of the year
def test_the_year_dividend_is_the_sum_of_its_quarters():
    quarters = [("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30"), ("10-01", "12-31")]

    def loaded(shown):
        data = payload()
        data["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {"units": {
            "USD/shares": [fact(0.25, f"2023-{start}", f"2023-{end}", "K23")
                           for start, end in shown]}}
        return load(data).get("dividends_per_share", 2023)
    assert loaded(quarters) == 1
    assert loaded(quarters[1:]) is None


# FedEx has a new fiscal year, so no earlier report has the same months of last year. The newest one
# may leave out a business that was sold. The estimate from the reports around it is 800.
@pytest.mark.parametrize(("months", "shown"), [(790, 1310), (650, None)])
def test_months_that_no_earlier_report_has(months, shown):
    data = payload()
    data["facts"]["us-gaap"]["Revenues"]["units"]["USD"] = [
        fact(500 * M, "2023-01-01", "2023-06-30", "Q23"),
        fact(1100 * M, "2023-01-01", "2023-12-31", "K23"),
        fact(months * M, "2023-01-01", "2023-09-30", "Q24"),
        fact(1000 * M, "2024-01-01", "2024-09-30", "Q24")]
    data = load(data)
    assert data.get("revenue", LTM) == shown
    assert any("Revenue is blank" in n for n in data.notes) == (shown is None)


# Hubbell's report for nine months shows the dividend of the last three only
def test_dividends_of_the_quarters_from_their_own_reports():
    data = payload()
    quarters = [("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30")]
    facts = [fact(1.2, "2023-01-01", "2023-12-31", "K23")]
    for year, amount, report in ((2023, 0.3, "Q23"), (2024, 0.35, "K23")):
        facts += [fact(amount, f"{year}-{a}", f"{year}-{b}", report) for a, b in quarters[:2]]
    facts += [fact(0.3, "2023-07-01", "2023-09-30", "Q24"),
              fact(0.35, "2024-07-01", "2024-09-30", "Q24")]
    data["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {
        "units": {"USD/shares": facts}}
    assert load(data).get("dividends_per_share", LTM) == pytest.approx(1.2 - 0.9 + 1.05)


# Comfort Systems tagged the depreciation of January to March as that of the whole year in a 10-Q
# Apollo's restated year in a 10-Q is right
@pytest.mark.parametrize(("quarter", "year"), [(12, 50), (13, 12)])
def test_a_quarter_tagged_as_the_fiscal_year(quarter, year):
    data = payload(PaymentsToAcquirePropertyPlantAndEquipment=(40, 50, 30, 35, 45))
    capex = data["facts"]["us-gaap"]["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"]
    capex += [fact(12 * M, "2023-01-01", "2023-12-31", "Q24"),
              fact(quarter * M, "2023-01-01", "2023-03-31", "Q24")]
    found = {r["part"]: r["value"] for r in last_twelve_months(data, "x").rows
             if r["item"] == "capex" and r["period"] == LTM}
    assert found.get(FULL_YEAR, 12 * M) == year * M


# SQM tagged last year's EPS for 2021. The next report has the right one.
@pytest.mark.parametrize(("first", "corrected", "used"), [
    (0.4, 1.5, 1.5), (1.5, 0.15, 1.5), (0.4, 0.5, 0.4)])
def test_an_eps_that_the_next_report_corrects(first, corrected, used):
    data = payload(NetIncomeLoss=(150, 120, 75, 90, 150))
    tags = data["facts"]["us-gaap"]
    by_report = {"K22": first, "K23": corrected}
    tags["EarningsPerShareDiluted"]["units"]["USD/shares"] = [
        fact(eps, "2022-01-01", "2022-12-31", report) for report, eps in by_report.items()]
    tags["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"] = [
        fact(100 * M, "2022-01-01", "2022-12-31", "K22")]
    loaded = load(data)
    assert loaded.get("eps_diluted", 2022) == used
    assert any("from the next report" in n for n in loaded.notes) == (used != first)
