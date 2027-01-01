from __future__ import annotations

from datetime import date

import pytest
from conftest import edgar_fact
from test_ltm import FILED, M, fact, nine_months_and_years, payload

from ifrsflow.company_data import load_company
from ifrsflow.ltm import LTM, PRIOR, QUARTER_DIVIDEND, last_twelve_months
from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
from ifrsflow.storage import (
    init_db,
    note_update,
    replace_ltm,
    upsert_company,
    upsert_rows,
)

DEPRECIATION = "DepreciationDepletionAndAmortization"


def load(data):
    con = init_db(":memory:")
    upsert_company(con, Company("cik:1", "Test", cik="1"))
    upsert_rows(con, normalize_edgar(data, "cik:1"))
    replace_ltm(con, "cik:1", last_twelve_months(data, "cik:1"))
    note_update(con, "cik:1", "reports", date(2024, 12, 2))
    return load_company(con, "cik:1", 10)


# Like Alphabet: only the balance sheet has a count, in millions here
def without_cover_count(year_end=96, newest=95, split=1.0):
    data = payload(split=split)
    data["facts"]["dei"] = {}
    data["facts"]["us-gaap"]["CommonStockSharesOutstanding"] = {"units": {"shares": [
        fact(97 * M, None, "2022-12-31", "K23"), fact(year_end * M, None, "2023-12-31", "K23"),
        fact(year_end * M * split, None, "2023-12-31", "Q24"),
        fact(newest * M * split, None, "2024-09-30", "Q24")]}}
    return data


def test_balance_sheet_count_when_the_cover_page_has_none():
    data = load(without_cover_count())
    assert data.get("shares_outstanding", 2023) == 96
    assert data.get("shares_outstanding", LTM) == 95
    assert any(n.startswith("Shares outstanding for 2023, LTM 9/2024 are from the balance sheet")
               for n in data.notes)


def test_the_cover_count_is_preferred():
    with_both = without_cover_count()
    with_both["facts"]["dei"] = payload()["facts"]["dei"]
    data = load(with_both)
    assert (data.get("shares_outstanding", 2023), data.get("shares_outstanding", LTM)) == (99, 98)
    assert not any("from the balance sheet" in n for n in data.notes)


@pytest.mark.parametrize("count", [
    130,     # issued shares, with those the company has bought back
    40,      # one of several share classes
    0.095,   # in thousands
])
def test_a_doubtful_balance_sheet_count_is_not_used(count):
    data = load(without_cover_count(year_end=count, newest=count))
    assert data.get("shares_outstanding", 2023) is None
    assert data.get("shares_outstanding", LTM) is None


# 150 million shares now, on average 100 million over the nine months
def growing_count(quarter=None):
    data = without_cover_count(year_end=60, newest=150)
    tags = data["facts"]["us-gaap"]
    counts = nine_months_and_years((50, 60, 50, 55, 100), M)
    if quarter:
        counts.append(fact(quarter * M, "2024-07-01", "2024-09-30", "Q24"))
    tags["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": counts}}
    del tags["EarningsPerShareDiluted"]
    return data


def test_the_newest_count_is_compared_with_the_average_of_the_quarter():
    data = load(growing_count(quarter=148))
    assert data.get("shares_outstanding", LTM) == 150
    assert not any("Market cap uses the average share count" in n for n in data.notes)


def test_a_note_when_the_balance_sheet_count_is_not_used():
    data = growing_count()
    note = next(n for n in load(data).notes if n.startswith("Market cap uses the average share count"))
    assert "for LTM 9/2024 (not 150 million):" in note  # 2023 fits
    data["facts"]["dei"] = payload()["facts"]["dei"]  # the cover page has a count
    data = load(data)
    assert data.get("shares_unused", LTM) is None
    assert not any("Market cap uses the average share count" in n for n in data.notes)


def test_the_count_of_the_year_before_is_not_used():
    data = without_cover_count()
    counts = data["facts"]["us-gaap"]["CommonStockSharesOutstanding"]["units"]
    counts["shares"] = counts["shares"][:1]  # the 2023 report, but only the count of 2022
    assert load(data).get("shares_outstanding", 2023) is None


def test_balance_sheet_count_after_a_split():
    data = load(without_cover_count(split=20))
    assert data.get("shares_outstanding", 2023) == 96  # as reported then, like the share price
    assert data.get("shares_outstanding", LTM) == 95 * 20


def test_balance_sheet_count_is_compared_with_eps_when_no_average_is_tagged():
    data = without_cover_count()
    del data["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]
    assert load(data).get("shares_outstanding", 2023) == 96
    del data["facts"]["us-gaap"]["EarningsPerShareDiluted"]
    assert load(data).get("shares_outstanding", 2023) is None  # nothing to compare with


# Coca-Cola's reports of 2018 say 4,306 shares
def test_average_count_tagged_in_millions_is_left_out():
    data = payload()
    counts = data["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]
    counts["shares"] = nine_months_and_years((100, 100, 100, 100, 100))
    data = load(data)
    assert data.values.get("shares_diluted_avg", {}) == {}
    assert data.get("eps_diluted", LTM) == pytest.approx(1.8)


# ConocoPhillips' 2018 report shows the 2016 count, 1,245,440, but not the EPS of 2016
def test_a_count_in_thousands_is_left_out_also_without_its_eps():
    data = payload()
    tags = data["facts"]["us-gaap"]
    counts = tags["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"]
    counts[0]["val"] = counts[1]["val"] = 100_000
    counts[2]["val"] = 100_000
    eps = tags["EarningsPerShareDiluted"]["units"]["USD/shares"]
    del eps[1:3]  # none at all for 2023: then the cover page's count shows the mistake
    data = load(data)
    assert not {2022, 2023} & set(data.values.get("shares_diluted_avg", {}))


def test_depreciation_alone_is_not_depreciation_and_amortisation():
    data = payload()
    tags = data["facts"]["us-gaap"]
    tags["Depreciation"] = tags.pop(DEPRECIATION)
    assert load(data).values.get("depreciation_amortization") is None


# Apple's reports until 2017 used the other tag for property and equipment only
def test_the_cash_flow_statement_line_is_preferred():
    data = payload(DepreciationAmortizationAndAccretionNet=(60, 62, 45, 46, 55))
    data = load(data)
    assert data.get("depreciation_amortization", 2023) == 62
    assert data.get("depreciation_amortization", LTM) == 62 - 46 + 55


def periods_of(data, item):
    return {r["period"] for r in last_twelve_months(data, "cik:1").rows if r["item"] == item}


# Changes what one report says about some months
def restate(data, tag, start, end, report, value):
    for unit in data["facts"]["us-gaap"][tag]["units"].values():
        for f in unit:
            if (f.get("start"), f["end"], f["accn"]) == (start, end, FILED[report][0]):
                f["val"] = value


# Johnson & Johnson, October 2023: the newest report shows last year's months without the business
# it had just spun off, but the other parts of that sum still include it
def test_earlier_twelve_months_are_blank_if_only_their_newest_part_is_restated():
    data = payload()
    assert periods_of(data, "revenue") == {LTM, PRIOR}
    restate(data, "Revenues", "2023-01-01", "2023-09-30", "Q24", 600 * M)
    assert periods_of(data, "revenue") == set()


def test_months_restated_by_the_annual_report_can_be_combined():
    data = payload()
    restate(data, "Revenues", "2023-01-01", "2023-09-30", "Q24", 700 * M)
    assert LTM not in periods_of(data, "revenue")
    data["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        fact(700 * M, "2023-01-01", "2023-09-30", "K23"))
    assert LTM in periods_of(data, "revenue")


# Honeywell, 2026: the annual report had already left out one business, and then another was spun off
@pytest.mark.parametrize(("months", "shown"), [(720, True), (400, False)])
def test_months_restated_like_the_annual_report_before_them(months, shown):
    data = payload()
    restate(data, "Revenues", "2022-01-01", "2022-12-31", "K23", 900 * M)
    restate(data, "Revenues", "2023-01-01", "2023-09-30", "Q24", months * M)
    # the report of 2022 with the first nine months of it
    data["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(edgar_fact(
        822 * M, "2022-09-30", "0000000001-22-000003", "2022-11-01", start="2022-01-01",
        form="10-Q"))
    assert periods_of(data, "revenue") == ({LTM, PRIOR} if shown else set())


def amend_annual_report(data, tag, value, filed):
    data["facts"]["us-gaap"][tag]["units"]["USD"].append(edgar_fact(
        value * M, "2023-12-31", "0000000001-24-000020", filed, start="2023-01-01", form="10-K/A"))


def test_a_full_year_restated_after_the_newest_report():
    data = payload()
    amend_annual_report(data, "Revenues", 1100, "2024-11-20")  # the same figure again
    assert LTM in periods_of(data, "revenue")
    amend_annual_report(data, "Revenues", 900, "2024-11-21")
    data = load(data)
    assert data.get("revenue", LTM) is None
    assert any("restated the full year, but not last year's months" in n for n in data.notes)


@pytest.mark.parametrize(("months", "expected"), [
    (650, 900 - 650 + 1000),  # both were corrected
    (800, 900 - 800 + 1000),  # the newest report leaves the months as they were
    (300, None),              # more than the amended report explains: a spin-off as well?
])
def test_a_full_year_restated_before_the_newest_report(months, expected):
    data = payload()
    amend_annual_report(data, "Revenues", 900, "2024-06-20")
    restate(data, "Revenues", "2023-01-01", "2023-09-30", "Q24", months * M)
    data = load(data)
    assert data.get("revenue", LTM) == expected
    assert any("Revenue is blank" in n for n in data.notes) == (expected is None)


# NVIDIA's report for fiscal 2018 gives a quarter's revenue the dates of a half-year
def test_a_wrong_date_in_the_annual_report_is_no_restatement():
    data = payload()
    data["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        fact(270 * M, "2023-01-01", "2023-09-30", "K23"))
    assert LTM in periods_of(data, "revenue")


# Apple, 2010: the report a year later corrects the EPS of the same months
def test_earlier_eps_is_the_corrected_one():
    data = payload()
    restate(data, "EarningsPerShareDiluted", "2022-01-01", "2022-09-30", "Q23", 0.80)
    for tag, unit, value in (("EarningsPerShareDiluted", "USD/shares", 0.75),
                             ("NetIncomeLoss", "USD", 75 * M)):
        data["facts"]["us-gaap"][tag]["units"][unit].append(edgar_fact(
            value, "2022-09-30", "0000000001-22-000003", "2022-11-01", start="2022-01-01",
            form="10-Q"))
    assert load(data).get("eps_diluted", PRIOR) == pytest.approx(1.00 - 0.80 + 0.90)


# Coca-Cola's third quarter ends between 26 September and 2 October
@pytest.mark.parametrize(("last_day", "days"), [("2024-10-05", 371), ("2024-10-02", None)])
def test_a_note_when_the_twelve_months_are_not_a_year(last_day, days):
    data = payload()
    for tag in data["facts"]["us-gaap"].values():
        for unit in tag["units"].values():
            for f in unit:
                f["end"] = f["end"].replace("2024-09-30", last_day)
    notes = [n for n in load(data).notes if "days, because" in n]
    if days is None:
        assert notes == []
    else:
        assert notes[0].startswith(f"LTM 10/2024 covers {days} days, because") and "+1.6%" in notes[0]


def test_notes_have_no_finnish():
    data = payload()
    del data["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]
    note = next(n for n in load(data).notes if n.startswith("Average share count not reported"))
    assert "Osakemäärä" not in note


# Current assets of 900 in the newest report: cash 250, receivables 300 and these
def with_securities(**newest):
    data = payload()
    for tag, value in {"AccountsReceivableNetCurrent": 300, **newest}.items():
        data["facts"]["us-gaap"][tag] = {"units": {"USD": [fact(value * M, None, "2024-09-30", "Q24")]}}
    return load(data)


# NVIDIA tags its marketable shares with a tag that does not say if they are current
def test_shares_are_current_only_if_they_complete_the_current_assets():
    data = with_securities(DebtSecuritiesCurrent=100, EquitySecuritiesFvNi=250)
    assert (data.get("securities_current", LTM), data.get("marketable_shares", LTM)) == (100, 250)
    data = with_securities(DebtSecuritiesCurrent=100, EquitySecuritiesFvNi=240)
    assert (data.get("securities_current", LTM), data.get("marketable_shares", LTM)) == (100, None)


# Coca-Cola's balance sheet line, but other companies include long-term ones
def test_marketable_securities_that_may_be_long_term():
    data = with_securities(MarketableSecurities=310, OtherShortTermInvestments=40)
    assert data.get("securities_current", LTM) == 310
    assert data.get("other_short_term_investments", LTM) == 40
    # the earlier current assets of 600 have cash of 100 and nothing else that is known
    assert data.unknown_securities == {2022: 500, 2023: 500, PRIOR: 500}
    assert "Net debt is left blank for 2022, 2023, LTM 9/2023" in "".join(data.notes)
    data = with_securities(ShortTermInvestments=350, OtherShortTermInvestments=40)  # part of it
    assert data.get("securities_current", LTM) == 350
    assert data.get("other_short_term_investments", LTM) is None
    assert with_securities(MarketableSecurities=500).get("securities_current", LTM) is None


def test_the_tag_that_says_current_is_preferred():
    data = with_securities(MarketableSecuritiesCurrent=350, EquitySecuritiesFvNi=90,
                           AvailableForSaleSecuritiesDebtSecurities=700)
    assert (data.get("securities_current", LTM), data.get("marketable_shares", LTM)) == (350, None)


def test_notes_use_the_headings_of_the_columns():
    data = payload()
    tags = data["facts"]["us-gaap"]
    tags["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"] = tags.pop(
        "StockholdersEquity")
    notes = load(data).notes
    assert any("not tagged for 2022, 2023, LTM 9/2024, LTM 9/2023:" in n for n in notes)
    assert not any("LTM-" in n for n in notes)


# Dividends per share of the quarters. The shares were split before the newest report, which shows
# this and last year's months on the new basis.
def with_quarterly_dividends(last_year, this_year, split=1):
    data = payload(split=split)
    starts = ("01-01", "04-01", "07-01", "10-01")
    ends = ("03-31", "06-30", "09-30", "12-31")
    facts = []
    for year, quarters in ((2023, last_year), (2024, this_year)):
        for i, dividend in enumerate(quarters):
            newest = year == 2024 and i == len(quarters) - 1
            basis = split if newest else 1
            accn, filed = FILED["Q24"] if newest else (f"0000000001-{year - 2000}-00001{i}",
                                                       f"{year + i // 3}-{(i * 3 + 5) % 12:02}-01")
            form = "10-K" if i == 3 else "10-Q"
            total = sum(quarters[:i]) / basis + dividend
            facts.append(edgar_fact(total, f"{year}-{ends[i]}", accn, filed,
                                    start=f"{year}-01-01", form=form))
            if 0 < i < 3:
                facts.append(edgar_fact(dividend, f"{year}-{ends[i]}", accn, filed,
                                        start=f"{year}-{starts[i]}", form=form))
    data["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {"units": {"USD/shares": facts}}
    return data


@pytest.mark.parametrize(("last_year", "this_year", "shown"), [
    ((0.25, 0.25, 0.25, 0.25), (0.25, 0.27, 0.27), True),
    ((0.25, 0.25, 0.25, 0.25), (0.25, 0.25, 0.30), True),    # just raised
    ((0.01, 0.01, 0.01, 0.01), (0.01, 0.25, 0.25), True),    # NVIDIA, October 2026
    ((0.01, 0.01, 0.01, 0.01), (0.01, 0.01, 0.25), False),   # not yet known to be the new rate
    ((0.25, 0.25, 0.25, 0.25), (0.25, 0.25, 2.25), False),   # a special dividend
    ((0.25, 0.25, 0.25, 0.25), (0.25, 2.25, 0.25), True),    # the quarter after it
    ((0.25, 0, 0.25, 0), (0.25, 0, 0.25), False),            # twice a year
    ((0.50, 0, 0, 0), (0, 0, 0.60), False),                  # once a year
])
def test_which_dividends_can_be_a_quarterly_rate(last_year, this_year, shown):
    data = load(with_quarterly_dividends(last_year, this_year))
    assert data.get(QUARTER_DIVIDEND, LTM) == (this_year[-1] if shown else None)


# 10 for 1: the quarter before was 0.25, or 0.025 a new share
@pytest.mark.parametrize(("newest", "shown"), [(0.026, True), (0.225, False)])
def test_quarterly_dividend_through_a_split(newest, shown):
    data = load(with_quarterly_dividends((0.25,) * 4, (0.25, 0.25, newest), split=10))
    assert data.get(QUARTER_DIVIDEND, LTM) == (newest if shown else None)


# Honeywell, 1 for 2 and then a cut: last year's months are only shown on the new share basis
def test_a_lower_dividend_after_a_reverse_split():
    data = with_quarterly_dividends((0.25,) * 4, (0.25, 0.5, 0.2), split=0.5)
    dividends = data["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"]["units"]["USD/shares"]
    dividends.append(fact(1.5, "2023-01-01", "2023-09-30", "Q24"))
    assert load(data).get(QUARTER_DIVIDEND, LTM) is None
    dividends.append(fact(0.25, "2023-10-01", "2023-12-31", "K23"))
    assert load(data).get(QUARTER_DIVIDEND, LTM) == 0.2


@pytest.mark.parametrize(("last_year", "newest", "shown"), [
    ((0.25, 0.25, 0.25, 0.25), 0.27, True),
    ((0.25, 0, 0.25, 0), 0.25, False),
    ((0.50, 0, 0, 0), 0.60, False),
])
def test_quarterly_dividend_in_the_first_quarter(last_year, newest, shown):
    data = with_quarterly_dividends(last_year, (newest,))
    for tag, body in data["facts"]["us-gaap"].items():  # the other figures of three months
        if tag != "CommonStockDividendsPerShareDeclared":
            for unit in body["units"].values():
                for f in unit:
                    f["end"] = f["end"].replace("-09-30", "-03-31")
    assert load(data).get(QUARTER_DIVIDEND, LTM) == (newest if shown else None)


# A company with 20-F reports has no 10-Qs, and usually only pictures of its 6-Ks
@pytest.mark.parametrize(("forms", "expected"), [("10-Q", True), ("6-K", True), ("", False)])
def test_whether_the_company_has_interim_reports(forms, expected):
    data = payload()
    for tag in data["facts"]["us-gaap"].values():
        for unit, facts in tag["units"].items():
            tag["units"][unit] = [{**f, "form": "20-F" if f["form"] == "10-K" else forms}
                                  for f in facts if f["form"] == "10-K" or forms]
    data = load(data)
    assert (data.has_interim, data.interim_read, data.ltm_problem) == (expected, expected, None)


def test_a_company_with_nothing_newer_than_its_annual_report_has_interim_reports():
    data = payload()
    for tag in data["facts"]["us-gaap"].values():
        for unit, facts in tag["units"].items():
            tag["units"][unit] = [f for f in facts if f["accn"] != FILED["Q24"][0]]
    data = load(data)
    assert data.has_interim and data.interim_read and not data.ltm


def test_interim_reports_are_unknown_until_they_are_read():
    con = init_db(":memory:")
    upsert_company(con, Company("cik:1", "Test", cik="1"))
    upsert_rows(con, normalize_edgar(payload(), "cik:1"))
    data = load_company(con, "cik:1", 10)
    assert data.has_interim and not data.interim_read


def test_the_reason_when_last_years_months_are_missing():
    data = payload()
    for tag, body in data["facts"]["us-gaap"].items():
        for unit, facts in body["units"].items():
            if tag == "Revenues":
                body["units"][unit] = [f for f in facts if (f.get("start"), f["end"]) != (
                    "2023-01-01", "2023-09-30")]
    assert "Revenue is blank: no report shows it for the same months of last year" in "".join(
        load(data).notes)
    for body in data["facts"]["us-gaap"].values():
        for unit, facts in body["units"].items():
            body["units"][unit] = [f for f in facts if (f.get("start"), f["end"]) != (
                "2023-01-01", "2023-09-30")]
    assert load(data).ltm_problem.startswith("no report has the same months of last year")


# Coca-Cola: one line in quarterly reports, two in the annual one
def with_loans_and_notes(newest=73, other=348):
    data = payload()
    for tag, facts in {
            "LongTermDebtCurrent": [fact(50 * M, None, "2024-09-30", "Q24")],
            "NotesAndLoansPayable": [fact(newest * M, None, "2024-09-30", "Q24"),
                                     fact(4557 * M, None, "2023-12-31", "Q24")],
            "CommercialPaper": [fact(4209 * M, None, "2023-12-31", "K23")],
            "OtherShortTermBorrowings": [fact(other * M, None, "2023-12-31", "K23")]}.items():
        data["facts"]["us-gaap"][tag] = {"units": {"USD": facts}}
    return load(data)


def test_loans_and_notes_payable_are_debt_if_the_annual_report_proves_it():
    data = with_loans_and_notes()
    assert data.debt[LTM].components == {"debt_noncurrent": 500 * M, "debt_current": 50 * M,
                                         "short_term_borrowings": 73 * M}
    assert not any("NotesAndLoansPayable" in n for n in data.notes)
    data = with_loans_and_notes(other=300)  # not the same amount: it may include other debt
    assert data.debt[LTM].components == {"debt_noncurrent": 500 * M, "debt_current": 50 * M}
    assert any("73.0 million tagged us-gaap:NotesAndLoansPayable is not counted" in n
               for n in data.notes)
