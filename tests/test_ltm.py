from __future__ import annotations

from datetime import date

import pytest
from conftest import chart_ranges, edgar_fact
from openpyxl import load_workbook

from ifrsflow.excel import export_company
from ifrsflow.ltm import LTM, PRIOR, last_twelve_months
from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
from ifrsflow.storage import (
    init_db,
    note_update,
    replace_ltm,
    upsert_company,
    upsert_rows,
)

M = 1e6
FILED = {"K22": ("0000000001-23-000001", "2023-02-01"), "K23": ("0000000001-24-000001", "2024-02-01"),
         "Q23": ("0000000001-23-000003", "2023-11-01"), "Q24": ("0000000001-24-000003", "2024-11-01")}
# years 2022 and 2023, nine months of 2022, 2023 and 2024 (the 10-Q also shows the year before)
FLOWS = {
    "Revenues": (1000, 1100, 740, 800, 1000),
    "OperatingIncomeLoss": (200, 220, 150, 160, 240),
    "DepreciationDepletionAndAmortization": (40, 40, 30, 30, 36),
    "InterestExpense": (10, 10, 7, 7, 9),
    "NetIncomeLoss": (100, 120, 75, 90, 150),
    "NetCashProvidedByUsedInOperatingActivities": (180, 200, 130, 140, 200),
    "PaymentsToAcquirePropertyPlantAndEquipment": (50, 50, 35, 35, 45),
}
EPS = (1.00, 1.20, 0.75, 0.90, 1.50)
# at the ends of 2022, September 2023, 2023 and September 2024
BALANCES = {"Assets": (2000, 2050, 2100, 2500), "StockholdersEquity": (900, 950, 1000, 1200),
            "Liabilities": (1100, 1100, 1100, 1300),
            "LiabilitiesAndStockholdersEquity": (2000, 2050, 2100, 2500),
            "LiabilitiesCurrent": (300, 300, 300, 400), "AssetsCurrent": (600, 600, 600, 900),
            "CashAndCashEquivalentsAtCarryingValue": (100, 100, 100, 250),
            "LongTermDebtNoncurrent": (300, 300, 300, 500)}


def fact(value, start, end, report):
    accn, filed = FILED[report]
    return edgar_fact(value, end, accn, filed, start=start,
                      form="10-K" if report.startswith("K") else "10-Q")


# `newest_basis` is a share split between the 10-K and the last 10-Q
def nine_months_and_years(values, scale=1.0, newest_basis=1.0):
    y22, y23, q22, q23, q24 = (v * scale for v in values)
    return [fact(y22, "2022-01-01", "2022-12-31", "K22"), fact(y22, "2022-01-01", "2022-12-31", "K23"),
            fact(y23, "2023-01-01", "2023-12-31", "K23"),
            fact(q22, "2022-01-01", "2022-09-30", "Q23"), fact(q23, "2023-01-01", "2023-09-30", "Q23"),
            fact(q23 * newest_basis, "2023-01-01", "2023-09-30", "Q24"),
            fact(q24 * newest_basis, "2024-01-01", "2024-09-30", "Q24")]


def payload(split=1.0, **changed):
    gaap = {tag: {"units": {"USD": nine_months_and_years(v, M)}}
            for tag, v in {**FLOWS, **changed}.items() if v}
    for tag, (y22, q23, y23, q24) in BALANCES.items():
        gaap[tag] = {"units": {"USD": [
            fact(y22 * M, None, "2022-12-31", "K22"), fact(q23 * M, None, "2023-09-30", "Q23"),
            fact(y23 * M, None, "2023-12-31", "K23"), fact(y23 * M, None, "2023-12-31", "Q24"),
            fact(q24 * M, None, "2024-09-30", "Q24")]}}
    gaap["EarningsPerShareDiluted"] = {"units": {"USD/shares": nine_months_and_years(
        EPS, newest_basis=1 / split)}}
    gaap["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {
        "shares": nine_months_and_years((100, 100, 100, 100, 100), M, newest_basis=split)}}
    cover = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        fact(99 * M, None, "2024-01-20", "K23"), fact(98 * M * split, None, "2024-10-20", "Q24")]}}}
    return {"cik": 1, "entityName": "Test", "facts": {"us-gaap": gaap, "dei": cover}}


@pytest.fixture
def workbook(tmp_path):
    def make(data, price="latest,30,USD,t,2024-12-01,", today=date(2024, 12, 2), read=True,
             newer_report=None):
        con, company = init_db(":memory:"), Company("cik:1", "Test", cik="1", ticker="T")
        upsert_company(con, company)
        upsert_rows(con, normalize_edgar(data, "cik:1"))
        if read:
            ltm = last_twelve_months(data, "cik:1")
            ltm.newer_report = newer_report
            replace_ltm(con, "cik:1", ltm)
            note_update(con, "cik:1", "reports", date(2024, 12, 2))
        prices = tmp_path / "p.csv"
        prices.write_text("fiscal_year,price,currency,source,retrieved,split_since_report,"
                          "shares_per_adr\n"
                          f"{price}\n")
        path = export_company(con, company, tmp_path / "t.xlsx", prices_csv=prices, today=today)
        return load_workbook(path, data_only=True)
    return make


def row(sheet, label):
    return next([c.value for c in r] for r in sheet.iter_rows() if r[0].value == label)


def starting(sheet, text):
    return next(([c.value for c in r] for r in sheet.iter_rows()
                 if str(r[0].value).startswith(text)), None)


def test_latest_valuation_uses_the_last_twelve_months(workbook):
    wb = workbook(payload())
    val = wb["Valuation"]
    eps = 1.20 - 0.90 + 1.50
    ebitda = (220 - 160 + 240) + (40 - 30 + 36)
    fcf = (200 - 140 + 200) - (50 - 35 + 45)
    market_cap, net_debt = 30 * 98, 500 - 250  # share count of October, debt of September
    expected = {"Diluted EPS": eps, "P/E": 30 / eps, "Market capitalisation": market_cap,
                "P/B": market_cap / 1200, "P/S": market_cap / 1300, "Net debt": net_debt,
                "EV/EBITDA": (market_cap + net_debt) / ebitda, "FCF yield": fcf / market_cap,
                "EPS growth": eps / (1.00 - 0.75 + 0.90) - 1}
    for name, value in expected.items():
        assert row(val, name)[4] == pytest.approx(value), name
    summary = wb["Summary"]
    assert row(summary, "P/E (last 12 months)")[1] == pytest.approx(30 / eps)
    assert starting(summary, "T  ·  Last 12 months (LTM) to 2024-09-30  ·  10-Q filed 2024-11-01")
    for warning in ("Old figures", "Old share price", "The date of the share", "New reports"):
        assert not starting(summary, warning)
    assert row(summary, "Revenue")[1] == pytest.approx(1300)


def test_growth_compares_twelve_months_with_twelve_months(workbook):
    wb = workbook(payload())
    ratios = wb["Ratios"]
    assert [c.value for c in ratios[4]][2:] == [2022, 2023, "LTM 9/2024", "LTM 9/2023"]
    assert row(ratios, "Revenue growth")[4] == pytest.approx(1300 / (1000 - 740 + 800) - 1)
    assert row(ratios, "Return on equity (ROE)")[4] == pytest.approx(180 / ((1200 + 950) / 2))
    # the yearly columns stay as they were
    assert row(ratios, "Revenue growth")[3] == pytest.approx(0.1)
    assert row(wb["Income statement"], "Revenue")[2:6] == pytest.approx([1000, 1100, 1300, 1060])


def test_charts_end_with_the_last_twelve_months(workbook):
    charts = chart_ranges(workbook(payload())["Summary"])
    # C and D are years, E is LTM; F is the same months a year earlier and is not drawn
    assert charts["Revenue and net income (USD m)"] == ["Income statement!C5:E5",
                                                        "Income statement!C14:E14"]
    assert charts["Margins (% of revenue)"] == ["Ratios!C8:E8", "Ratios!C9:E9"]  # no gross margin
    assert charts["Net income and free cash flow (USD m)"] == ["Income statement!C14:E14",
                                                               "Cash flow!C7:E7"]


def test_charts_end_with_the_last_year_when_the_newest_months_are_blank(workbook):
    data = payload()
    revenue = data["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    data["facts"]["us-gaap"]["Revenues"]["units"]["USD"] = [
        f for f in revenue if f["accn"] != FILED["Q24"][0]]
    charts = chart_ranges(workbook(data)["Summary"])
    assert charts["Revenue and net income (USD m, to FY2023)"][0] == "Income statement!C5:D5"
    assert charts["Net income and free cash flow (USD m)"][0] == "Income statement!C14:E14"


def test_the_parts_are_shown(workbook):
    sheet = workbook(payload())["Last 12 months"]
    assert row(sheet, "Revenue")[1:5] == pytest.approx([1100, 800, 1000, 1300])
    assert row(sheet, "Total assets")[1:5] == [None, None, None, 2500]
    assert row(sheet, "Diluted EPS")[1:5] == pytest.approx([1.2, 0.9, 1.5, 1.8])


# The 10-Q is on the new share basis, the 10-K is not. The prices file may or may not have the
# split.
@pytest.mark.parametrize("typed", ["", "the split"])
@pytest.mark.parametrize("split", [1.25, 2, 10, 1 / 35])
def test_split_since_the_annual_report(workbook, split, typed):
    wb = workbook(payload(split=split),
                  f"latest,{30 / split},USD,t,2024-12-01,{split if typed else ''}")
    val = wb["Valuation"]
    assert row(val, "Diluted EPS")[4] == pytest.approx(1.8 / split)
    assert row(val, "P/E")[4] == pytest.approx(30 / 1.8)
    assert row(val, "Market capitalisation")[4] == pytest.approx(30 * 98)
    assert row(val, "EPS growth")[4] == pytest.approx(1.8 / 1.15 - 1)
    factor = "Share-split factor (today's shares per share then)"
    assert row(wb["Cash flow"], factor)[2:5] == pytest.approx([split, split, 1])


def test_different_tags_are_not_mixed(workbook):
    data = payload()
    tags = data["facts"]["us-gaap"]
    # the annual report has another, wider D&A tag than the interim reports
    units = tags["DepreciationDepletionAndAmortization"]["units"]["USD"]
    tags["DepreciationAndAmortization"] = {"units": {"USD": [f for f in units if f["form"] == "10-Q"]}}
    tags["DepreciationDepletionAndAmortization"]["units"]["USD"] = [
        f for f in units if f["form"] == "10-K"]
    wb = workbook(data)
    assert row(wb["Valuation"], "EV/EBITDA")[4] in (None, "")
    assert any("LTM 9/2024: Depreciation amortization is blank" in str(c.value)
               for c in wb["Sources"]["A"])


def test_nothing_newer_than_the_annual_report(workbook):
    data = payload()
    for tag in data["facts"]["us-gaap"].values():
        for unit, facts in tag["units"].items():
            tag["units"][unit] = [f for f in facts if f["accn"] != FILED["Q24"][0]]
    assert last_twelve_months(data, "cik:1").rows == []
    wb = workbook(data)
    assert "Last 12 months" not in wb.sheetnames
    assert row(wb["Summary"], "P/E (FY2023 earnings)")[1] == pytest.approx(30 / 1.2)
    assert starting(wb["Summary"], "Old figures: they are 11 months old.")


def test_old_interim_figures_are_not_used_with_a_newer_annual_report():
    data = payload()
    for tag, unit in (("NetIncomeLoss", "USD"), ("Revenues", "USD")):
        data["facts"]["us-gaap"][tag]["units"][unit].append(edgar_fact(
            1e8, "2024-12-31", "0000000001-25-000001", "2025-02-01", start="2024-01-01"))
    assert last_twelve_months(data, "cik:1").rows == []


def test_debt_is_blank_when_the_interim_report_shows_only_part_of_it(workbook):
    data = payload()
    debt = data["facts"]["us-gaap"]["LongTermDebtNoncurrent"]["units"]["USD"]
    data["facts"]["us-gaap"]["LongTermDebtNoncurrent"]["units"]["USD"] = [
        f for f in debt if f["accn"] != FILED["Q24"][0]]
    data["facts"]["us-gaap"]["CommercialPaper"] = {"units": {"USD": [
        fact(20 * M, None, "2024-09-30", "Q24")]}}
    wb = workbook(data)
    assert row(wb["Valuation"], "Net debt")[4] in (None, "")
    assert row(wb["Valuation"], "P/E")[4] == pytest.approx(30 / 1.8)
    assert starting(wb["Summary"], "Blank because: no long-term borrowings are tagged, "
                                   "unlike at other dates (EV, net gearing, ROI)")


def test_every_part_has_its_own_period():
    rows = {(r["period"], r["part"]): (str(r["period_start"]), str(r["period_end"]))
            for r in last_twelve_months(payload(), "cik:1").rows if r["item"] == "revenue"}
    assert rows == {(LTM, "year"): ("2023-01-01", "2023-12-31"),
                    (LTM, "minus"): ("2023-01-01", "2023-09-30"),
                    (LTM, "plus"): ("2024-01-01", "2024-09-30"),
                    (PRIOR, "year"): ("2022-01-01", "2022-12-31"),
                    (PRIOR, "minus"): ("2022-01-01", "2022-09-30"),
                    (PRIOR, "plus"): ("2023-01-01", "2023-09-30")}


def test_split_after_the_newest_report(workbook):
    val = workbook(payload(split=2), f"latest,{30 / 6},USD,t,2024-12-01,3")["Valuation"]
    assert row(val, "P/E")[4] == pytest.approx(30 / 1.8)


def test_split_is_known_without_eps(workbook):
    data = payload(split=10)
    eps = data["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]
    eps["USD/shares"] = [f for f in eps["USD/shares"] if f["form"] == "10-K"]
    val = workbook(data, "latest,3,USD,t,2024-12-01,10")["Valuation"]
    assert row(val, "P/E")[4] in (None, "")
    assert row(val, "Market capitalisation")[4] == pytest.approx(30 * 98)


# A merger paid in shares doubles the count, but not that of last year's months
def test_new_shares_are_not_a_split(workbook):
    data = payload()
    counts = data["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]
    counts["shares"][-1]["val"] = 200 * M
    data["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"][-1]["val"] = 200 * M
    wb = workbook(data)
    assert row(wb["Valuation"], "Diluted EPS")[4] == pytest.approx(1.8)
    assert row(wb["Valuation"], "Market capitalisation")[4] == pytest.approx(30 * 200)
    assert row(wb["Summary"], "Share count growth")[1:4] == [pytest.approx(1), 0.02, "FLAG"]


# After a spin-off the new report restates last year's months, but not the full year
def test_restated_months_are_not_combined_with_the_old_full_year(workbook):
    data = payload()
    revenue = data["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    restated = next(f for f in revenue if f["val"] == 800 * M and f["accn"] == FILED["Q24"][0])
    restated["val"] = 600 * M
    wb = workbook(data)
    assert row(wb["Income statement"], "Revenue")[4] in (None, "")
    assert row(wb["Valuation"], "P/E")[4] == pytest.approx(30 / 1.8)
    assert any("LTM 9/2024: Revenue is blank: the company has since restated" in str(c.value)
               for c in wb["Sources"]["A"])


def test_costs_with_different_signs(workbook):
    data = payload()
    for f in data["facts"]["us-gaap"]["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"]:
        if f["form"] == "10-K":
            f["val"] *= -1
    assert row(workbook(data)["Cash flow"], "Capital expenditure")[4] == pytest.approx(60)


def test_a_renamed_tag_with_the_same_amounts(workbook):
    data = payload(PaymentsOfDividends=(20, 22, 15, 16, 18))
    tags = data["facts"]["us-gaap"]
    old = tags["PaymentsOfDividends"]["units"]["USD"]
    newest = FILED["Q24"][0]
    tags["PaymentsOfDividendsCommonStock"] = {"units": {"USD": [
        f for f in old if f["accn"] == newest]}}
    tags["PaymentsOfDividends"]["units"]["USD"] = [f for f in old if f["accn"] != newest]
    assert row(workbook(data)["Cash flow"], "Dividends paid")[4] == pytest.approx(22 - 16 + 18)


def test_a_wrong_date_in_the_report_does_not_stop_the_program(workbook):
    data = payload()
    eps = data["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
    eps.append(fact(0.6, "2024-07-01", "2024-10-31", "Q24"))
    assert row(workbook(data)["Valuation"], "P/E")[4] == pytest.approx(30 / 1.8)


def test_a_short_amendment_does_not_replace_the_report(workbook):
    data = payload()
    accn, filed = "0000000001-24-000009", "2024-11-20"
    tags = data["facts"]["us-gaap"]
    for tag, value, start in (("Assets", 2500, None), ("NetIncomeLoss", 150, "2024-01-01")):
        tags[tag]["units"]["USD"].append(edgar_fact(value * M, "2024-09-30", accn, filed, start=start,
                                                    form="10-Q/A"))
    assert row(workbook(data)["Valuation"], "Net debt")[4] == pytest.approx(250)


def test_the_dividend_of_the_newest_quarter(workbook):
    data = payload()  # 0.10 a quarter last year, then 0.10, 0.12 and 0.12
    dividends = nine_months_and_years((0.4, 0.4, 0.3, 0.3, 0.34))
    newest = fact(0.12, "2024-07-01", "2024-09-30", "Q24")
    data["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {"units": {
        "USD/shares": [*dividends, newest]}}
    summary = workbook(data)["Summary"]
    assert row(summary, "Dividend yield")[1] == pytest.approx(0.44 / 30)
    assert row(summary, "Dividend yield, newest quarter × 4")[1] == pytest.approx(0.48 / 30)
    newest["val"] = 0.34  # one payment a year is no quarterly rate
    assert not starting(workbook(data)["Summary"], "Dividend yield, newest quarter")


# 0.1 a share each quarter on 100 million shares; `newest` was paid in the last nine months
def with_dividends(newest):
    data = payload(PaymentsOfDividends=(40, 40, 30, 30, newest))
    data["facts"]["us-gaap"]["CommonStockDividendsPerShareDeclared"] = {"units": {
        "USD/shares": nine_months_and_years((0.4, 0.4, 0.3, 0.3, 0.3))}}
    return data


# Coca-Cola, October 2026
def test_a_fifth_dividend_payment_is_not_in_the_ratios(workbook):
    helper = "Dividends for the ratios (see Sources)"
    wb = workbook(with_dividends(40))
    assert row(wb["Cash flow"], "Dividends paid")[4] == pytest.approx(50)  # as reported
    assert row(wb["Cash flow"], helper)[2:5] == pytest.approx([40, 40, 40])
    assert row(wb["Valuation"], "Payout ratio")[4] == pytest.approx(40 / 180)
    assert row(wb["Valuation"], "Shareholder yield")[4] == pytest.approx(40 / (30 * 98))
    assert row(wb["Summary"], "Dividends / free cash flow")[1] == pytest.approx(40 / 200)
    assert starting(wb["Sources"], "Note: Dividends paid in LTM 9/2024 (50 million) differ")
    wb = workbook(with_dividends(33))  # 43 is within 10%
    assert row(wb["Valuation"], "Payout ratio")[4] == pytest.approx(43 / 180)
    assert not starting(wb["Cash flow"], helper)


def test_unknown_buybacks_are_not_zero(workbook):
    data = with_dividends(30)
    val = workbook(data)["Valuation"]  # never tagged: there are none
    assert row(val, "Shareholder yield")[4] == pytest.approx(40 / (30 * 98))
    data["facts"]["us-gaap"]["PaymentsForRepurchaseOfCommonStock"] = {"units": {
        "USD": nine_months_and_years((50, 60, 40, 45, 50), M)}}
    val = workbook(data)["Valuation"]
    assert row(val, "Shareholder yield")[4] == pytest.approx((40 + 65) / (30 * 98))
    # the newest report has no buybacks tagged, so the twelve months cannot be calculated
    units = data["facts"]["us-gaap"]["PaymentsForRepurchaseOfCommonStock"]["units"]
    units["USD"] = [f for f in units["USD"] if f["accn"] != FILED["Q24"][0]]
    wb = workbook(data)
    assert row(wb["Valuation"], "Shareholder yield")[4] in (None, "")
    text = row(wb["Valuation"], "Missing inputs (why a value is blank)")
    assert "buybacks could not be calculated" in text[4] and "buybacks" not in (text[3] or "")


# Compared with the same months five years earlier, through a 2-for-1 split in 2021
def test_growth_over_exactly_five_years(workbook):
    data = payload()
    eps, shares, revenue = [], [], data["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    for y in range(2018, 2024):  # every report shows its own year and the one before
        for start, end, months, form, accn, filed in (
                (f"{y}-01-01", f"{y}-12-31", 12, "10-K", f"0000000001-{y - 1999}-000001",
                 f"{y + 1}-02-01"),
                (f"{y}-01-01", f"{y}-09-30", 9, "10-Q", f"0000000001-{y - 2000}-000003",
                 f"{y}-11-01")):
            if y < 2022 or (y, months) == (2022, 9):  # the others are in payload()
                revenue.append(edgar_fact(100 * M, end, accn, filed, start=start, form=form))
            for back in (0, 1):
                year = y - back
                basis = 2 if y < 2021 else 1
                each = {2018: 0.48, 2019: 0.6}.get(year, 1.2) * months / 12
                dates = [f"{year}{d[4:]}" for d in (start, end)]
                eps.append(edgar_fact(each * basis, dates[1], accn, filed, start=dates[0],
                                      form=form))
                shares.append(edgar_fact(100 * M / basis, dates[1], accn, filed, start=dates[0],
                                         form=form))
    gaap = data["facts"]["us-gaap"]
    newest = [fact(0.9, "2023-01-01", "2023-09-30", "Q24"),
              fact(1.5, "2024-01-01", "2024-09-30", "Q24")]
    gaap["EarningsPerShareDiluted"]["units"]["USD/shares"] = eps + newest
    gaap["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"] = shares + [
        {**f, "val": 100 * M} for f in newest]
    then = 0.48 - 0.36 + 0.45
    val = workbook(data)["Valuation"]
    assert row(val, "EPS CAGR (5 years)")[-1] == pytest.approx((1.8 / then) ** (1 / 5) - 1)


@pytest.mark.parametrize(("price", "expected"), [
    ("latest,30,USD,t,2024-06-01,", "Old share price: 184 days old"),
    ("latest,30,USD,t,,", "The date of the share price is not known"),
    ("latest,30,USD,t,2025-06-01,", "The date of the share price is in the future"),
])
def test_an_old_price_is_not_shown_without_a_warning(workbook, price, expected):
    assert starting(workbook(payload(), price)["Summary"], expected)


def test_figures_that_may_be_old_have_a_warning(workbook):
    summary = workbook(payload(), today=date(2025, 1, 31))["Summary"]
    assert starting(summary, "New reports were last looked for on 2024-12-02")
    summary = workbook(payload(), read=False)["Summary"]  # stored by an earlier version
    assert starting(summary, "Quarterly reports have not been read yet")
    data = payload()
    assets = data["facts"]["us-gaap"]["Assets"]["units"]
    assets["USD"] = [f for f in assets["USD"] if f["end"] != "2024-09-30"]
    summary = workbook(data)["Summary"]
    assert starting(summary, "There is a newer quarterly report, but its balance sheet could not")
    assert starting(summary, "P/E (FY2023 earnings)")


def test_profit_from_outside_operations_is_pointed_out(workbook):
    pretax = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    # operating income of the last twelve months is 300
    summary = workbook(payload(**{pretax: (190, 210, 140, 150, 340)}))["Summary"]
    warning = starting(summary, "25% of the profit is from outside operations")[0]
    assert warning.endswith(f"P/E would be about {round(30 / 1.8 * 400 / 300, 1)} without it.")
    assert row(summary, "Profit from outside operations")[1:4] == [pytest.approx(0.25), 0.1, "FLAG"]
    summary = workbook(payload(**{pretax: (190, 210, 140, 150, 231)}))["Summary"]
    assert not starting(summary, "3% of the profit") and row(
        summary, "Profit from outside operations")[3] == "OK"


# Duke Energy, whose last two reports are in SEC's list but not in its data
def test_a_newer_report_whose_figures_are_missing(workbook):
    def notes(**given):
        rows = workbook(payload(), **given)["Summary"].iter_rows(max_col=1, values_only=True)
        return [text for text, in rows if str(text).startswith("A newer report is out")]
    assert notes() == []
    assert notes(newer_report="10-Q filed 2024-11-30") == [
        ("A newer report is out (10-Q filed 2024-11-30), but its figures are not in SEC's data yet: "
         "look them up.")]


# TSMC: one ADR is five shares
def test_the_price_of_an_adr(workbook):
    data = payload()
    for tag in data["facts"]["us-gaap"].values():
        for unit, facts in tag["units"].items():
            tag["units"][unit] = [{**f, "form": "20-F"} for f in facts if f["form"] == "10-K"]

    def summary(ratio):
        sheet = workbook(data, price=f"latest,30,USD,t,2024-12-01,,{ratio}")["Summary"]
        texts = [str(r[0].value) for r in sheet.iter_rows()]
        return row(sheet, "P/E (FY2023 earnings)")[1], [t for t in texts if "ADR" in t]
    pe, notes = summary("")
    assert pe == pytest.approx(30 / 1.2)
    assert len(notes) == 1 and notes[0].startswith("Is the price that of an ADR?")
    pe, notes = summary(5)
    assert pe == pytest.approx(6 / 1.2)
    assert notes == ["The price is that of an ADR, divided by 5 shares."]
    assert summary(1)[1] == []
