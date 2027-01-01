from __future__ import annotations

from datetime import date

import pytest
from conftest import edgar_fact
from test_data_gaps import load
from test_general_checks import with_balances
from test_ltm import EPS, M, nine_months_and_years, payload

from ifrsflow import facts as checks
from ifrsflow.debt import evaluate
from ifrsflow.debt_facts import (
    add_debt_drawn,
    check_borrowings,
    check_debt,
    check_leases,
)
from ifrsflow.ltm import LTM
from ifrsflow.models import Fact
from ifrsflow.pershare import check_per_share
from ifrsflow.tags import (
    BANK_REVENUE,
    CORRECTED_UNIT,
    DEBT_DRAWN,
    DEPRECIATION_LINES,
    DEPRECIATION_PART,
    IN_BORROWINGS,
    MAYBE_IN_DEBT,
    TRUST_COUNT,
    UNFIT_EPS,
)
from ifrsflow.validate import find_doubts

START, END = date(2023, 1, 1), date(2023, 12, 31)
NET_INCOME, DIVIDENDS = "NetIncomeLoss", "PaymentsOfDividendsCommonStock"
EPS_TAG, DPS_TAG = "EarningsPerShareDiluted", "CommonStockDividendsPerShareDeclared"
SHARES = "WeightedAverageNumberOfDilutedSharesOutstanding"


# One report's figures, by the tag's name
def report(values, balance=False, prefix="us-gaap", form="10-K", filing="r1", start=START, end=END,
           unit="USD"):
    def unit_of(tag):
        if "PerShare" in tag:
            return f"{unit}/shares"
        return "shares" if "Shares" in tag else unit

    return [Fact(filing, form, date(2024, 2, 1), f"{prefix}:{tag}", None if balance else start, end,
                 float(value), unit_of(tag)) for tag, value in values.items()]


def by_tag(facts):
    return {f.tag.removeprefix("us-gaap:").removeprefix("ifrs-full:"): f.value for f in facts}


@pytest.mark.parametrize("eps,shares,found", [
    (-0.59, 180 * M, {EPS_TAG: -0.59}),
    (-59.0, 180 * M, {f"{EPS_TAG} {CORRECTED_UNIT}": -0.59}),  # cents, as BAT in its pence
    (-590.0, 180 * M, {f"{EPS_TAG} {CORRECTED_UNIT}": -0.59}),  # Bloom Energy
    (0.59, 180 * M, {UNFIT_EPS: 0.59}),  # a profit per share with a loss
])
def test_eps_is_compared_with_net_income_per_share(eps, shares, found):
    facts = check_per_share(report({NET_INCOME: -106.2 * M, SHARES: shares, EPS_TAG: eps}))
    assert {tag: value for tag, value in by_tag(facts).items() if tag not in (
        NET_INCOME, SHARES)} == found


# Preferred dividends can turn a small profit into a loss per share
def test_a_loss_per_share_with_a_profit_is_kept():
    facts = check_per_share(report({NET_INCOME: 10 * M, SHARES: 100 * M, EPS_TAG: -0.10}))
    assert by_tag(facts)[EPS_TAG] == -0.10


def test_a_share_count_in_thousands_does_not_change_eps():
    facts = report({NET_INCOME: 100 * M, SHARES: 0.1 * M, EPS_TAG: 1.0})
    facts += report({"CommonStockSharesOutstanding": 100 * M}, balance=True)
    assert by_tag(check_per_share(facts))[EPS_TAG] == 1.0


@pytest.mark.parametrize("dps,paid,found", [
    (0.80, 80, {DPS_TAG: 0.80}),
    (80.0, 80, {f"{DPS_TAG} {CORRECTED_UNIT}": 0.80}),  # GSK's pence
])
def test_the_dividend_is_compared_with_dividends_paid(dps, paid, found):
    facts = check_per_share(report({NET_INCOME: 100 * M, SHARES: 100 * M, EPS_TAG: 1.0,
                                    DIVIDENDS: paid * M, DPS_TAG: dps}))
    assert {tag: v for tag, v in by_tag(facts).items() if tag.startswith(DPS_TAG)} == found


# AIG's report has 0.32, and the next one 1.28 for the same year
def test_one_quarter_is_not_the_dividend_of_the_year():
    values = {NET_INCOME: 500 * M, SHARES: 100 * M, EPS_TAG: 5.0, DIVIDENDS: 128 * M}
    facts = check_per_share(report({**values, DPS_TAG: 0.32})
                            + report({**values, DPS_TAG: 1.28}, filing="r2"))
    assert [f.value for f in facts if f.tag.endswith(DPS_TAG)] == [1.28]


def test_continuing_eps_is_used_when_nothing_was_sold():
    tag = "IncomeLossFromContinuingOperationsPerDilutedShare"
    values = {NET_INCOME: 100 * M, SHARES: 100 * M, tag: 1.0}
    assert tag in by_tag(check_per_share(report(values)))
    sold = {"IncomeLossFromDiscontinuedOperationsNetOfTax": 20 * M}
    assert tag not in by_tag(check_per_share(report({**values, **sold})))


# Restated to almost nothing: NVIDIA's other income of nine months went from 3,418 to -8
def test_last_year_restated_to_nothing_is_not_mixed_with_the_old_year():
    data = payload(OtherNonoperatingIncomeExpense=(50, 90, 30, 60, 70))
    assert load(data).get("other_income", LTM) == 100
    facts = data["facts"]["us-gaap"]["OtherNonoperatingIncomeExpense"]["units"]["USD"]
    facts[5]["val"] = -1 * M
    assert load(data).get("other_income", LTM) is None


def ifrs_balance(**values):
    return report(values, balance=True, prefix="ifrs-full", form="20-F")


# Unilever tags its bonds as borrowings, Novartis its long-term debt and what is due of it
@pytest.mark.parametrize("values,kept", [
    ({"Borrowings": 100, "BondsIssued": 100, "NoncurrentFinancialLiabilities": 110}, False),
    ({"Borrowings": 100, "LongtermBorrowings": 90, "ShorttermBorrowings": 30}, False),
    ({"Borrowings": 100, "NetDebt": 100, "LongtermBorrowings": 90}, False),  # GSK
    ({"Borrowings": 100, "LongtermBorrowings": 80, "ShorttermBorrowings": 20}, True),
])
def test_borrowings_that_are_not_all_of_the_debt(values, kept):
    assert ("Borrowings" in by_tag(check_borrowings(ifrs_balance(**values)))) is kept


LIABILITIES = {"NoncurrentLiabilities": 1000, "LongtermBorrowings": 700,
               "DeferredTaxLiabilities": 200, "NoncurrentLeaseLiabilities": 100}


@pytest.mark.parametrize("changed,place", [
    ({}, None),  # Sanofi: the other lines leave exactly the leases
    ({"DeferredTaxLiabilities": 300}, IN_BORROWINGS),  # Novo Nordisk: they leave nothing
    ({"DeferredTaxLiabilities": 250}, MAYBE_IN_DEBT),
])
def test_the_other_liabilities_show_where_the_leases_are(changed, place):
    tags = by_tag(check_leases(ifrs_balance(**{**LIABILITIES, **changed})))
    lease = "NoncurrentLeaseLiabilities"
    assert (f"{lease} {place}" if place else lease) in tags


# Vodafone and BAT tag one total in the notes and never the two sides
def test_leases_without_a_line_of_their_own_are_in_the_borrowings():
    tags = by_tag(check_leases(ifrs_balance(LongtermBorrowings=700, LeaseLiabilities=100)))
    assert f"LeaseLiabilities {IN_BORROWINGS}" in tags


def test_unclear_leases_are_added_and_noted():
    lines = {"debt_noncurrent": (700.0 * M, "ifrs-full:LongtermBorrowings"),
             "debt_current": (100.0 * M, "ifrs-full:CurrentBorrowings"),
             "lease_noncurrent": (90.0 * M, f"ifrs-full:NoncurrentLeaseLiabilities {MAYBE_IN_DEBT}")}
    debt = evaluate(lines, notes_tagged=True, current_liabilities=None)
    assert sum(debt.components.values()) == 890 * M
    assert debt.unclear_leases == 90 * M


def test_commercial_paper_inside_the_current_portion():
    lines = {"Assets": 9000, "LongTermDebtNoncurrent": 2000, "LongTermDebtCurrent": 227}
    grainger = by_tag(check_debt(report({**lines, "CommercialPaper": 225}, balance=True)))
    assert "CommercialPaper" not in grainger
    other = by_tag(check_debt(report({**lines, "CommercialPaper": 900}, balance=True)))
    assert other["CommercialPaper"] == 900


def test_convertible_notes_are_the_debt_if_there_is_no_other():
    data = with_balances(ConvertibleLongTermNotesPayable=(480, 488))
    del data["facts"]["us-gaap"]["LongTermDebtNoncurrent"]
    data = load(data)
    assert sum(data.debt[LTM].components.values()) == 488 * M


# Robinhood
def test_short_term_loans_drawn_but_not_tagged_as_debt():
    flows = report({"ProceedsFromShortTermDebt": 900, "RepaymentsOfShortTermDebt": 600})
    assert next(f.value for f in add_debt_drawn(flows) if f.tag == DEBT_DRAWN) == 300
    tagged = report({"ShortTermBorrowings": 300}, balance=True)
    assert not any(f.tag == DEBT_DRAWN for f in add_debt_drawn(flows + tagged))


def test_debt_above_all_liabilities_is_blank():
    data = load(with_balances(LongTermDebtNoncurrent=(300, 1400)))  # liabilities are 1,300
    assert "more than all liabilities" in data.debt[LTM].problem
    assert not data.debt[2023].problem


def test_a_net_debt_of_the_company_that_differs_is_a_doubt():
    data = load(with_balances())
    assert not any("own net debt" in text for text in find_doubts(data))
    data.values["net_debt_tagged"] = {LTM: 450.0}  # 500 of debt - 250 of cash is 250
    assert any("own net debt is 450 million, but 250 here" in text for text in find_doubts(data))


def test_revenue_of_a_bank():
    facts = checks.add_bank_revenue(report({
        "InterestIncomeExpenseNet": 6900, "NoninterestIncome": 2700,
        "RevenueFromContractWithCustomerExcludingAssessedTax": 1657}))
    assert [f.value for f in facts if f.tag == BANK_REVENUE] == [9600]
    assert not any("RevenueFromContract" in f.tag for f in facts)


RESTRICTED = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"


def test_cash_that_includes_the_short_term_investments():
    lines = {RESTRICTED: 5488, "ShortTermInvestments": 4611, "InventoryNet": 12_000}
    full = checks.check_cash(report({**lines, "AssetsCurrent": 19_000}, balance=True))
    assert "ShortTermInvestments" not in by_tag(full)  # Target
    room = checks.check_cash(report({**lines, "AssetsCurrent": 24_000}, balance=True))
    assert "ShortTermInvestments" in by_tag(room)


def test_cash_without_the_restricted_part():
    facts = checks.check_cash(report({RESTRICTED: 1345, "Cash": 1274}, balance=True))
    assert by_tag(facts) == {"Cash": 1274}


# CD Projekt: 1,154 of current assets, of which 337 are deposits with no other line for them
@pytest.mark.parametrize("current_assets,kept", [(1154.1, True), (900.0, False)])
def test_deposits_count_when_the_current_assets_have_room(current_assets, kept):
    name = checks.LINE_OF_DEPOSITS.removeprefix("ifrs-full:")
    facts = report({"CurrentAssets": current_assets, "CashAndCashEquivalents": 277.6,
                    "OtherCurrentFinancialAssets": 279.5, "TradeAndOtherCurrentReceivables": 236.8,
                    name: 337.33}, balance=True, prefix="ifrs-full", form="ESEF", unit="PLN")
    assert (name in by_tag(checks.check_securities(facts))) is kept


def test_depreciation_and_the_amortisation_line_of_the_cash_flow_statement():
    values = {"Depreciation": 300, "AmortizationOfIntangibleAssets": 2380,
              "AdjustmentForAmortization": 2386}
    facts = report(values) + report(values, form="10-Q", filing="q1", end=date(2023, 9, 30))
    sums = [f.value for f in checks.add_depreciation(facts) if f.tag == DEPRECIATION_LINES]
    assert sums == [2686, 2686]


def test_depreciation_that_is_smaller_than_the_companys_own_line():
    own = Fact("r1", "ESEF", END, checks.OWN_DEPRECIATION, START, END, 103.6, "PLN")
    tag = "AdjustmentsForDepreciationAndAmortisationExpense"
    facts = report({tag: 13.8}, prefix="ifrs-full", form="ESEF", unit="PLN")
    assert next(f.tag for f in checks.check_depreciation([*facts, own])) == DEPRECIATION_PART
    assert [f.tag for f in checks.check_depreciation(facts)] == [f"ifrs-full:{tag}"]


def test_the_name_of_a_companys_own_depreciation_line():
    names = ("cdprojektsa:AdjustmentsForResearchAndDevelopmentExpenseRecognizedAsCostOfSales",
             "abc:DepreciationOfAssets", "ifrs-full:DepreciationExpense", "abc:ProfitBeforeDepreciation")
    assert [bool(checks.OWN_LINES.match(name)) for name in names] == [True, True, False, False]


# Eight reports whose cover page has about 5.5% more shares than EPS
def cover_and_basic(more):
    facts = []
    for i, share in enumerate(more):
        end, filing = date(2016 + i, 12, 31), f"r{i}"
        facts += report({"WeightedAverageNumberOfSharesOutstandingBasic": 900 * M}, filing=filing,
                        start=date(2016 + i, 1, 1), end=end)
        facts.append(Fact(filing, "10-K", end, checks.COVER_COUNT, None, end, 900 * M * (1 + share),
                          "shares"))
    return facts


@pytest.mark.parametrize("more,in_trust", [
    ([0.053, 0.055, 0.054, 0.054, 0.051, 0.053, 0.055, 0.055], True),  # Eli Lilly
    ([0.053, 0.055, 0.054, 0.054, 0.051, 0.053, 0.055, 0.095], False),  # new shares
    ([0.055] * 7, False),
])
def test_shares_in_a_trust(more, in_trust):
    tags = {f.tag for f in checks.check_trust_shares(cover_and_basic(more))}
    assert (TRUST_COUNT in tags) is in_trust


def test_a_note_when_market_cap_uses_the_average_count():
    data = payload()
    data["facts"]["dei"] = {}
    assert any(n.startswith("Market cap uses the average diluted share count for") for n in
               load(data).notes)


# WEC has one tag in its annual reports and another in the interim ones
def test_capex_tags_that_differ_between_annual_and_interim_reports():
    data = payload()
    tags = data["facts"]["us-gaap"]
    found = tags["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"]
    tags["PaymentsToAcquireProductiveAssets"] = {"units": {"USD": [
        f for f in found if f["form"] == "10-Q"]}}
    tags["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"] = [
        f for f in found if f["form"] == "10-K"]
    assert load(data).get("capex", LTM) == 60


# A later report shows the year's EPS after a split of the shares
@pytest.mark.parametrize("later,kept", [(1.20, True), (0.24, False)])
def test_eps_that_only_a_later_report_shows(later, kept):
    data = payload()
    first, second = "0000000001-24-000001", "0000000001-25-000001"
    eps = data["facts"]["us-gaap"][EPS_TAG]["units"]["USD/shares"]
    eps[:] = [f for f in eps if f["accn"] != first]
    eps.append(edgar_fact(later, "2023-12-31", second, "2025-02-01", start="2023-01-01"))
    for tag, value in (("NetIncomeLoss", 150), ("Revenues", 1200)):
        data["facts"]["us-gaap"][tag]["units"]["USD"].append(
            edgar_fact(value * M, "2024-12-31", second, "2025-02-01", start="2024-01-01"))
    data = load(data)
    assert data.get("eps_diluted", 2023) == (later if kept else None)
    assert any(n.startswith("EPS is left blank for 2023") for n in data.notes) is not kept


def test_eps_of_a_whole_payload_in_cents():
    data = payload()
    data["facts"]["us-gaap"][EPS_TAG]["units"]["USD/shares"] = nine_months_and_years(
        [100 * x for x in EPS])
    data = load(data)
    assert data.get("eps_diluted", 2023) == 1.20
    assert data.get("eps_diluted", LTM) == pytest.approx(1.80)
    assert any("Diluted EPS for" in n and "wrong unit" in n for n in data.notes)
