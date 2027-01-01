from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from test_data_gaps import load
from test_general_checks import with_balances
from test_ltm import M, nine_months_and_years, payload
from test_plausibility import (
    DIVIDENDS,
    DPS_TAG,
    EPS_TAG,
    NET_INCOME,
    SHARES,
    by_tag,
    report,
)

from ifrsflow import facts as checks
from ifrsflow.company_data import (
    CompanyData,
    Figure,
    _check_against_revenue,
    _check_business,
    _check_equity,
    _check_final_dividend,
)
from ifrsflow.ltm import LTM
from ifrsflow.pershare import check_per_share
from ifrsflow.sheets.gaps import _no_dividend
from ifrsflow.sources.edgar import _has_annual, _last_download
from ifrsflow.tags import (
    BANK_REVENUE,
    CAPEX_WITH_EXPLORATION,
    CORRECTED_UNIT,
    CUSTOMERS_CASH,
    PAID_TO_ALL,
    PAID_TO_OWNERS,
    UNFIT_EPS,
)
from ifrsflow.validate import find_doubts

CASH, WITH_RESTRICTED = ("CashAndCashEquivalentsAtCarryingValue",
                         "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents")
PROPOSED = ("DividendsProposedOrDeclaredBeforeFinancialStatementsAuthorisedForIssueButNotRecognised"
            "AsDistributionToOwnersPerShare")
YEARS = list(range(2019, 2025))


def company(tags=(), **values):
    data = CompanyData(YEARS, {}, {fy: date(fy, 12, 31) for fy in YEARS}, "EUR", [])
    for item, by_year in values.items():
        for fy, value in zip(YEARS, by_year):
            if value is not None:
                data.set(item, fy, value)
    figures = {(fy, item): Figure(fy, date(fy, 12, 31), item, value, "EUR", dict(tags).get(item, ""),
                                  "r", "20-F", date(fy + 1, 2, 1))
               for item, by_year in data.values.items() for fy, value in by_year.items()}
    return data, figures


def test_a_newest_quarter_in_cents():
    data = payload()
    data["facts"]["us-gaap"][DPS_TAG] = {"units": {"USD/shares": [
        {**f, "val": 100 * f["val"]} for f in nine_months_and_years((1.0, 1.0, 0.75, 0.75, 0.75))]
        + [{"start": "2024-07-01", "end": "2024-09-30", "val": 25.0, "accn": "Q24", "form": "10-Q",
            "filed": "2024-10-25"}]}}
    data["facts"]["us-gaap"][DIVIDENDS] = {"units": {"USD": [
        *nine_months_and_years((100, 100, 75, 75, 75), M),
        {"start": "2024-07-01", "end": "2024-09-30", "val": 25 * M, "accn": "Q24", "form": "10-Q",
         "filed": "2024-10-25"}]}}
    assert load(data).get("dividends_per_share", 2023) == pytest.approx(1.0)


@pytest.mark.parametrize("dps", [12.0, 21.0, 25.0])
def test_a_special_dividend_is_not_in_cents(dps):
    facts = check_per_share(report({NET_INCOME: 200 * M, SHARES: 100 * M, EPS_TAG: 2.0,
                                    DPS_TAG: dps, DIVIDENDS: 100 * M}))
    assert by_tag(facts)[DPS_TAG] == dps


def test_an_interim_dividend_in_cents_year_after_year():
    facts = [f for year in (2022, 2023) for f in report(
        {NET_INCOME: 5 * M, SHARES: 100 * M, EPS_TAG: 0.05, DPS_TAG: 4.5, DIVIDENDS: 9 * M},
        filing=str(year), start=date(year, 1, 1), end=date(year, 12, 31))]
    assert [f.value for f in check_per_share(facts) if CORRECTED_UNIT in f.tag] == [0.045, 0.045]


def test_eps_after_a_reverse_split_is_not_in_cents():
    old = [f for q in range(4) for f in report({NET_INCOME: -5 * M, SHARES: 100 * M, EPS_TAG: -0.05},
                                               filing=f"old{q}")]
    new = [replace(f, filed_date=date(2025, 2, 1)) for f in report(
        {NET_INCOME: -5 * M, SHARES: M, EPS_TAG: -5.0}, filing="new")]
    assert [f.value for f in check_per_share(old + new)
            if f.filing_id == "new" and EPS_TAG in f.tag] == [-5.0]


def test_a_loss_per_share_that_preferred_dividends_explain():
    values = {NET_INCOME: 2 * M, SHARES: 100 * M, EPS_TAG: -1.18}
    assert UNFIT_EPS in by_tag(check_per_share(report(values)))
    facts = check_per_share(report({**values, "DividendsPreferredStock": 120 * M}))
    assert by_tag(facts)[EPS_TAG] == -1.18


CONTRACTS = "RevenueFromContractWithCustomerExcludingAssessedTax"


@pytest.mark.parametrize("contracts,deposits,revenue", [
    (9000, 0, {CONTRACTS: 9000}),  # both are only in the notes
    (60, 0, {BANK_REVENUE: 70}),
    (9000, 5000, {BANK_REVENUE: 70}),
])
def test_interest_and_other_income_are_the_revenue_of_banks_only(contracts, deposits, revenue):
    facts = checks.add_bank_revenue(
        report({"InterestIncomeExpenseNet": 50, "NoninterestIncome": 20, CONTRACTS: contracts})
        + report({"Deposits": deposits}, balance=True))
    found = {f.tag.removeprefix("us-gaap:") if CONTRACTS in f.tag else f.tag: f.value for f in facts}
    assert {tag: found.get(tag) for tag in revenue} == revenue
    assert (CONTRACTS in found) == (CONTRACTS in revenue)


def test_a_bank_without_the_usual_tag_for_deposits():
    parts = report({"InterestIncomeExpenseNet": 500, "NoninterestIncome": 200})
    assert BANK_REVENUE in {f.tag for f in checks.add_bank_revenue(parts)}
    larger = report({"Revenues": 9000})
    assert checks.add_bank_revenue(parts + larger) == parts + larger


def test_customers_money_is_not_the_companys_cash():
    before = report({CASH: 1500, WITH_RESTRICTED: 90000}, balance=True, filing="r0",
                    end=date(2022, 12, 31))
    newest = report({WITH_RESTRICTED: 148000, "LiabilitiesCurrent": 150000}, balance=True)
    assert CUSTOMERS_CASH in {f.tag for f in checks.check_restricted_cash(before + newest)}
    later = report({CASH: 607}, balance=True, filing="q1", form="10-Q")
    found = checks.check_restricted_cash(before + newest + later)
    assert [f.value for f in found if f.filing_id == "r1" and f.tag.endswith(CASH)] == [607]


def test_cash_after_a_share_issue_is_not_customers_money():
    before = report({CASH: 8}, balance=True, filing="r0", end=date(2022, 12, 31))
    newest = report({WITH_RESTRICTED: 300, "LiabilitiesCurrent": 20}, balance=True)
    found = checks.check_restricted_cash(before + newest)
    assert not any(f.tag == CUSTOMERS_CASH for f in found)


def test_cash_equivalents_can_be_the_companys_cash():
    first = report({WITH_RESTRICTED: 2188, "CashEquivalentsAtCarryingValue": 841,
                    "RestrictedCashAndCashEquivalentsAtCarryingValue": 943,
                    "RestrictedCashAndCashEquivalentsNoncurrent": 404}, balance=True)
    later = report({WITH_RESTRICTED: 65091}, balance=True, filing="r2")  # with customers' money
    found = checks.check_restricted_cash(first + later)
    assert [f.value for f in found if f.tag == f"us-gaap:{CASH}"] == [841, 841]


# Chevron stopped tagging its cash alone in 2024
@pytest.mark.parametrize("current,cash", [(289, 12804), (0, 12804 + 289)])
def test_restricted_cash_is_subtracted_if_that_was_right_before(current, cash):
    parts = {"RestrictedCashCurrent": current, "RestrictedCashNoncurrent": 826}
    newest = report({WITH_RESTRICTED: 13919, **parts}, balance=True)
    before = report({CASH: 5000, WITH_RESTRICTED: 5100, "RestrictedCashCurrent": 60,
                     "RestrictedCashNoncurrent": 40}, balance=True, filing="r0",
                    end=date(2022, 12, 31))

    def newest_cash(facts):
        rows = checks.check_restricted_cash(facts)
        return next(f.value for f in rows if f.filing_id == "r1" and "CashCash" in f.tag)

    assert newest_cash(before + newest) == cash
    assert newest_cash(newest) == 13919  # nothing shows that the parts are all of it


def test_a_final_dividend_is_replaced_by_what_was_paid_in_the_year():
    data, figures = company(
        {"dividend_in_year": "in year", "dividends_paid": PAID_TO_OWNERS}.items(),
        dividends_per_share=[0.70] * 6, dividend_in_year=[None, None, 1.0, 1.05, 1.06, 1.086],
        dividends_paid=[100, 100, 100, 105, 106, 109], shares_diluted_avg=[100] * 6)
    _check_final_dividend(data, figures)
    assert data.values["dividends_per_share"] == {2021: 1.0, 2022: 1.05, 2023: 1.06, 2024: 1.086}
    assert data.whole_dividends == [2021, 2022, 2023, 2024]
    assert _no_dividend(data, 2020) == ("dividend per share is not shown: the tagged one is clearly "
                                        "less than what was paid")


def test_dividends_to_minority_owners_do_not_blank_the_dividend():
    data, figures = company(
        {"dividends_paid": PAID_TO_ALL}.items(), dividends_per_share=[1.0] * 6,
        dividends_paid=[120] * 6, shares_diluted_avg=[100] * 6, noncontrolling_interests=[50] * 6)
    _check_final_dividend(data, figures)
    assert len(data.values["dividends_per_share"]) == 6
    facts = report({PAID_TO_ALL.split(":")[1]: 120, PAID_TO_OWNERS.split(":")[1]: 100},
                   prefix="ifrs-full")
    rows = checks.items_for(facts[1].tag)[0][1], checks.items_for(facts[0].tag)[0][1]
    assert rows[0] < rows[1]  # the owners' tag comes first


def test_one_low_dividend_can_be_a_cut():
    data, figures = company(
        {"dividends_paid": PAID_TO_OWNERS}.items(), dividends_per_share=[2.2, 2.2, 1.8, 2.3, 2.5, 2.6],
        dividends_paid=[200, 220, 220, 250, 230, 250], shares_diluted_avg=[100] * 6)
    _check_final_dividend(data, figures)
    assert data.get("dividends_per_share", 2021) == 1.8


def test_the_newest_known_dividend_is_a_zero():
    data, _ = company(dividends_paid=[50, 50, 0, None, None, None])
    assert data.no_dividend(2024) == "none paid in FY2021"
    assert data.no_dividend(2020) is None


def test_a_wrong_eps_in_last_years_months():
    data = payload()
    units = data["facts"]["us-gaap"][EPS_TAG]["units"]["USD/shares"]
    for f in units:
        if f["start"] == "2023-01-01" and f["end"] == "2023-09-30":
            f["val"] *= 6
    result = load(data)
    assert result.get("eps_diluted", LTM) is None
    assert any("Diluted EPS is blank: the tagged EPS of some of the months" in n for n in result.notes)


def test_a_figure_restated_from_nothing():
    data = payload()
    data["facts"]["us-gaap"][NET_INCOME]["units"]["USD"][4]["val"] = 0  # 9/2023, first report
    assert load(data).get("net_income", LTM) is None


def test_operating_income_that_is_the_whole_revenue():
    data, _ = company(revenue=[100, 110, 120, 130, 140, 150],
                      operating_income=[100, 110, 120, 130, 140, 150])
    _check_against_revenue(data)
    assert "operating_income" not in data.values
    assert data.why_refused("operating_income", 2024) == "is tagged with the amount of the revenue"


@pytest.mark.parametrize("owed,current_assets,financial", [
    (800, None, True), (50, None, False), (800, 900, False)])  # Robinhood has current assets
def test_a_broker_owes_money_to_its_customers(owed, current_assets, financial):
    data, figures = company(customer_payables=[owed] * 6, total_assets=[1000] * 6, cash=[20] * 6,
                            current_assets=[current_assets] * 6)
    _check_business(data, figures)
    assert data.financial == financial
    assert any("cash of a bank or a broker" in note for note in data.notes) == financial


def test_capital_expenditure_with_exploration():
    facts = checks.add_exploration(report({
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": 9521,
        "PurchaseOfExplorationAndEvaluationAssets": 10541}, prefix="ifrs-full"))
    assert {f.tag: f.value for f in facts}[CAPEX_WITH_EXPLORATION] == 20062


@pytest.mark.parametrize("whole,used", [(1351, True), (2700, False)])  # Constellation Energy
def test_depreciation_in_the_cost_of_sales(whole, used):
    facts = checks.check_sold_depreciation(report({
        "CostOfGoodsAndServicesSoldDepreciationAndAmortization": 1351,
        "DepreciationDepletionAndAmortization": whole}))
    assert any(f.tag == checks.ALL_DEPRECIATION for f in facts) == used


def test_a_note_when_only_the_depreciation_in_the_cost_of_sales_is_tagged():
    data = payload()
    gaap = data["facts"]["us-gaap"]
    for tag in [tag for tag in gaap if "Depreciation" in tag]:
        del gaap[tag]
    gaap["CostOfGoodsAndServicesSoldDepreciationAndAmortization"] = {
        "units": {"USD": nine_months_and_years((80, 90, 60, 70, 75), M)}}
    result = load(data)
    assert result.get("depreciation_amortization", 2023) == 90
    assert any("the part that is in the cost of sales" in note for note in result.notes)


@pytest.mark.parametrize("extra,doubted", [(0.0, False), (0.5, True)])
def test_a_doubt_when_eps_of_the_twelve_months_is_off(extra, doubted):
    data, _ = company(net_income=[180] * 6, eps_diluted=[1.8] * 6, shares_diluted_avg=[100] * 6)
    for item, value in (("net_income", 200), ("eps_diluted", 2.0 + extra), ("shares_diluted_avg", 100)):
        data.set(item, LTM, value)
    data.ltm[LTM, "net_income"], data.year_end[LTM] = None, date(2025, 9, 30)
    assert any("EPS × shares" in doubt for doubt in find_doubts(data)) == doubted
    data.set("preferred_dividends", LTM, 5)
    assert not find_doubts(data)


def test_the_cover_count_is_used_if_the_other_is_of_issued_shares():
    facts = report({SHARES: 3000 * M})
    facts += report({"NumberOfSharesOutstanding": 3022 * M, "NumberOfSharesIssued": 3022 * M},
                    balance=True, prefix="ifrs-full")
    facts += report({"EntityCommonStockSharesOutstanding": 2902 * M}, balance=True, prefix="dei")
    found = by_tag(checks.check_share_counts(facts))
    assert "NumberOfSharesOutstanding" not in found
    assert found["dei:EntityCommonStockSharesOutstanding"] == 2902 * M


def test_a_share_split_without_eps():
    data = payload()
    gaap = data["facts"]["us-gaap"]
    del gaap[EPS_TAG]
    gaap[SHARES]["units"]["shares"][0]["val"] /= 8  # FY2022, first report
    result = load(data)
    assert result.values["split_step"][2022] == 8


def test_a_total_equity_that_does_not_fit_the_balance_sheet():
    data, _ = company(total_equity=[-47] * 6, equity_parent=[1004] * 6, total_assets=[3149] * 6,
                      total_liabilities=[2145] * 6)
    _check_equity(data)
    assert data.get("total_equity", 2024) == 1004


@pytest.mark.parametrize("content", [b"{}", b"{damaged"])
def test_a_damaged_old_download(tmp_path, content):
    path = tmp_path / "old.json"
    path.write_bytes(content)
    assert not _has_annual(_last_download(path))


def test_cash_with_restricted_cash_is_noted():
    data = with_balances(**{WITH_RESTRICTED: (32, 33)})
    data["facts"]["us-gaap"].pop(CASH, None)
    assert any("includes restricted cash, if there is any" in note for note in load(data).notes)
