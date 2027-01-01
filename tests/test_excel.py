from __future__ import annotations

import re
import zipfile
from dataclasses import replace
from datetime import date, datetime

import pytest
import test_ltm
from conftest import edgar_fact
from openpyxl import load_workbook

from ifrsflow.company_data import load_company, split_step
from ifrsflow.debt import DEBT_ITEMS
from ifrsflow.excel import export_company
from ifrsflow.facts import xbrl_json_facts
from ifrsflow.models import Company
from ifrsflow.normalize import annual_rows, normalize_edgar
from ifrsflow.pricefile import PriceFileError, load_prices, write_price_template
from ifrsflow.ratios import RATIO_LIST, VALUATION_LIST
from ifrsflow.sheets.gaps import missing_inputs
from ifrsflow.sheets.statements import (
    BALANCE_ROWS,
    CASHFLOW_ROWS,
    INCOME_ROWS,
    item_names,
)
from ifrsflow.storage import init_db, upsert_company, upsert_rows
from ifrsflow.tags import ITEMS
from ifrsflow.workbook import SHEETS, Book
from ifrsflow.xlformula import Evaluator, XLError

A23, A24 = "0000000001-24-000001", "0000000001-25-000001"
FILED23, FILED24 = "2024-02-15", "2025-02-14"

PRICED = "fiscal_year,price,currency,source,retrieved\n2024,25,USD,test,2025-01-02\n"
FINNISH = {"Income statement": "Suomeksi", "Balance sheet": "Suomeksi", "Cash flow": "Suomeksi",
           "Ratios": "Tunnusluku", "Valuation": "Tunnusluku", "DCF": "Suomeksi",
           "Ratio definitions": "Tunnusluku"}  # sheet: the heading of its Finnish column


# 2023 is in its own 10-K, and in the one for 2024 too if `restated23` is given
def flow(val23, val24, *, restated23=None):
    facts = [edgar_fact(val23, "2023-12-31", A23, FILED23, start="2023-01-01"),
             edgar_fact(val24, "2024-12-31", A24, FILED24, start="2024-01-01")]
    if restated23 is not None:
        facts.append(edgar_fact(restated23, "2023-12-31", A24, FILED24, start="2023-01-01"))
    return facts


def balance(val23, val24):
    return [edgar_fact(val23, "2023-12-31", A23, FILED23),
            edgar_fact(val24, "2024-12-31", A24, FILED24)]


# Two years of all statements, with a 4:1 share split in 2024. `override` replaces US-GAAP tags
# (None removes one) and `ifrs` adds ifrs-full tags.
def payload(ifrs=None, dei=None, **override):
    usd = {
        "Revenues": flow(1000, 1200),
        "CostOfRevenue": flow(600, 700),
        "OperatingIncomeLoss": flow(200, 260),
        "DepreciationDepletionAndAmortization": flow(40, 50),
        "InterestExpense": flow(10, 12),
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            flow(190, 248),
        "IncomeTaxExpenseBenefit": flow(40, 48),
        "NetIncomeLoss": flow(150, 200),
        "CashAndCashEquivalentsAtCarryingValue": balance(100, 150),
        "InventoryNet": balance(80, 90),
        "AssetsCurrent": balance(400, 500),
        "Assets": balance(2000, 2400),
        "LiabilitiesCurrent": balance(300, 400),
        "LongTermDebtNoncurrent": balance(500, 550),
        "LongTermDebtCurrent": balance(50, 60),
        "CommercialPaper": balance(20, 25),
        "Liabilities": balance(1200, 1400),
        "StockholdersEquity": balance(800, 1000),
        "LiabilitiesAndStockholdersEquity": balance(2000, 2400),
        "NetCashProvidedByUsedInOperatingActivities": flow(220, 280),
        "PaymentsToAcquirePropertyPlantAndEquipment": flow(70, 80),
        "PaymentsOfDividends": flow(30, 40),
        "PaymentsForRepurchaseOfCommonStock": flow(50, 60),
    }
    usd.update(override)
    facts = {tag: {"units": {"USD": v}} for tag, v in usd.items() if v is not None}
    # EPS 2023 = 4.00 as first reported, 1.00 after the 4:1 split (2024 report)
    facts["EarningsPerShareDiluted"] = {"units": {"USD/shares": override.get(
        "eps", flow(4.0, 1.25, restated23=1.0))}}
    facts["CommonStockDividendsPerShareDeclared"] = {"units": {"USD/shares": flow(0.8, 0.25)}}
    shares = override.get("shares", flow(37.5e6, 160e6))
    if shares is not None:
        facts["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": shares}}
    out = {"cik": 1, "entityName": "Test Corp", "facts": {"us-gaap": facts}}
    if dei:
        out["facts"]["dei"] = dei
    if ifrs:
        out["facts"]["ifrs-full"] = {tag: {"units": {"USD": v}} for tag, v in ifrs.items()}
    return out


@pytest.fixture
def export(tmp_path):
    def run(prices: str | None = None, ifrs=None, dei=None, **override):
        con = init_db(":memory:")
        company = Company(company_id="cik:1", name="Test Corp", cik="1", ticker="TEST",
                          accounting_standard="US-GAAP")
        upsert_company(con, company)
        upsert_rows(con, normalize_edgar(payload(ifrs, dei, **override), "cik:1"))
        run.con, run.company = con, company
        csv_path = None
        if prices:
            csv_path = tmp_path / "prices.csv"
            csv_path.write_text(prices)
        path = export_company(con, company, tmp_path / "t.xlsx", prices_csv=csv_path)
        return load_workbook(path), load_workbook(path, data_only=True)
    return run


def rows(ws, min_row=5):
    return {r[0].value: r for r in ws.iter_rows(min_row=min_row) if r[0].value}


def test_layout(export):
    wb, _ = export()
    assert wb.sheetnames == SHEETS
    inc = wb["Income statement"]
    assert [c.value for c in inc[4]][:4] == ["Item", "Suomeksi", 2023, 2024]
    assert inc.freeze_panes == "C5"
    assert inc["A5"].value == "Revenue" and inc["B5"].value == "Liikevaihto"
    assert inc["D5"].value == 1200 / 1e6  # millions
    assert inc["A5"].font.name == "Calibri" and not wb["Summary"].sheet_view.showGridLines
    assert wb["Summary"]["C2"].border.bottom.style == "medium"
    sources = wb["Sources"]
    assert sources["A2"].value.startswith("Test Corp: company id cik:1")
    header = next(r[0].row for r in sources.iter_rows() if r[0].value == "Fiscal year")
    assert all(sources.cell(r, 1).value.startswith("Note: ") for r in range(4, header - 1))
    assert sources.cell(header + 1, 9).value.startswith("us-gaap:")


def test_blank_results_are_text(tmp_path, export):
    # an untyped empty result reads as 0 in previews such as Quick Look
    export()
    with zipfile.ZipFile(tmp_path / "t.xlsx") as z:
        xml = "".join(z.read(n).decode() for n in z.namelist() if "worksheets/sheet" in n)
    assert "</f><v></v>" in xml
    assert not re.search(r'<c r="[A-Z]+\d+"(?: s="\d+")?><f>(?:(?!</f>).)*</f><v></v>', xml)


def test_derived_rows_are_formulas(export):
    wb, values = export()
    inc, inc_v = rows(wb["Income statement"]), rows(values["Income statement"])
    assert inc["EBITDA"][3].value.startswith("=IF(COUNT(")
    assert inc_v["EBITDA"][3].value == pytest.approx(310 / 1e6)
    assert inc_v["Gross profit"][3].value == pytest.approx(500 / 1e6)  # revenue − cost

    bal_v = rows(values["Balance sheet"])
    assert bal_v["Interest-bearing debt"][3].value == pytest.approx((550 + 60 + 25) / 1e6)
    assert "of which commercial paper" in bal_v

    cf_v = rows(values["Cash flow"])
    assert cf_v["Free cash flow"][3].value == pytest.approx(200 / 1e6)
    assert cf_v["Diluted EPS"][2].value == 4.0  # as first reported, matching that year's price
    assert cf_v["Share-split factor (today's shares per share then)"][2].value == 4


def test_ratios(export):
    _, values = export()
    r = rows(values["Ratios"])
    assert r["Net margin"][3].value == pytest.approx(200 / 1200)
    assert r["Quick ratio"][3].value == pytest.approx((500 - 90) / 400)
    assert r["Quick ratio"][3].value <= r["Current ratio"][3].value
    assert r["Liabilities to equity"][3].value == pytest.approx(1400 / 1000)
    assert r["Net gearing"][3].value == pytest.approx((635 - 150) / 1000)
    roi = (248 + 12) / (((1000 + 635) + (800 + 570)) / 2)
    assert r["Return on investment (ROI)"][3].value == pytest.approx(roi)
    assert r["Revenue growth"][2].value in ("", None)  # no prior year


def test_valuation_blank_without_prices(export):
    wb, values = export()
    v = rows(values["Valuation"])
    for name in ("Share price", "Market capitalisation", "P/E", "EV/EBITDA",
                 "Dividend yield"):
        assert all(c.value in ("", None) for c in v[name][2:]), name
    assert v["Net debt"][3].value == pytest.approx((635 - 150) / 1e6)
    # split-adjusted: 1.25 vs 4.00 / 4
    assert v["EPS growth"][3].value == pytest.approx(1.25 / 1.0 - 1)
    assert wb["Market data"]["C5"].fill.fgColor.rgb.endswith("FFF2CC")


def test_valuation_with_prices(export):
    prices = ("fiscal_year,price,currency,source,retrieved\n"
              "2024,25,USD,test,2025-01-02\n"
              "latest,30,USD,test,2025-03-01\n")
    wb, values = export(prices)
    v = rows(values["Valuation"])
    assert v["P/E"][3].value == pytest.approx(25 / 1.25)
    assert v["Market capitalisation"][3].value == pytest.approx(25 * 160)
    assert v["P/E"][4].value == pytest.approx(30 / 1.25)  # Latest column
    assert [c.value for c in wb["Valuation"][4]][4] == "Latest (2025-03-01)"
    assert v["P/E"][2].value in ("", None)  # no 2023 price
    summary = values["Summary"]
    assert any("Price source: test" in str(c.value) for c in summary["A"])


def test_foreign_price_needs_fx_rate(export):
    prices = "fiscal_year,price,currency,source,retrieved,fx_rate\n2024,25,EUR,test,,\n"
    _, values = export(prices)
    assert rows(values["Valuation"])["P/E"][3].value in ("", None)
    prices = "fiscal_year,price,currency,source,retrieved,fx_rate\n2024,25,EUR,test,,1.1\n"
    _, values = export(prices)
    assert rows(values["Valuation"])["P/E"][3].value == pytest.approx(25 * 1.1 / 1.25)


def test_debt_without_long_term_components(export):
    # JPM-like: only short-term borrowings; used to crash
    _, values = export(LongTermDebtNoncurrent=None, LongTermDebtCurrent=None,
                       CommercialPaper=None, ShortTermBorrowings=balance(70, 80))
    assert rows(values["Balance sheet"])["Interest-bearing debt"][3].value == \
        pytest.approx(80 / 1e6)


def test_debt_blank_when_long_term_debt_missing_that_year(export):
    _, values = export(LongTermDebtNoncurrent=[edgar_fact(500, "2023-12-31", A23, FILED23)],
                       LongTermDebtCurrent=None)
    debt = rows(values["Balance sheet"])["Interest-bearing debt"]
    assert debt[2].value == pytest.approx((500 + 20) / 1e6)
    assert debt[3].value in ("", None)  # only commercial paper in 2024: would mislead
    assert "no long-term borrowings are tagged, unlike at other dates" in missing_row(values)[1]


def test_split_factor_snaps_to_split_ratio(export):
    # restated EPS printed to the cent: 4.00 / 1.003 = 3.988 is a 4:1 split
    _, values = export(eps=flow(4.0, 1.25, restated23=1.003))
    cf = rows(values["Cash flow"])
    assert cf["Share-split factor (today's shares per share then)"][2].value == 4
    # a 10% restatement is not a split
    _, values = export(eps=flow(4.0, 4.5, restated23=3.6))
    cf = rows(values["Cash flow"])
    assert cf["Share-split factor (today's shares per share then)"][2].value == 1


def test_growth_blank_from_negative_base(export):
    _, values = export(NetIncomeLoss=flow(-50, 200), PaymentsOfDividends=flow(30, 40))
    assert rows(values["Ratios"])["Net income growth"][3].value in ("", None)
    assert rows(values["Valuation"])["Payout ratio"][2].value in ("", None)


@pytest.mark.parametrize("text", [
    "\ufefffiscal_year,price,currency,source,retrieved\n2024,25,USD,test,2025-01-02\n",
    "fiscal_year;price;currency;source;retrieved\n2024;25,0;USD;test;2025-01-02\n",
])
def test_price_file_formats(tmp_path, text):
    path = tmp_path / "p.csv"
    path.write_text(text, encoding="utf-8")
    assert load_prices(path)["2024"]["price"] == 25.0


@pytest.mark.parametrize(("text", "message"), [
    ("fiscal_year,price\n2024,\"1,234.5\"\n", "not a number"),
    ("fiscal_year,price,currency,source\nlatest,94,70,EUR,x\n", "decimal comma"),
    ("fiscal_year,price,retrieved\n2024,25,9/26/2025\n", "YYYY-MM-DD"),
    ("year,price\n2024,25\n", "missing column"),
    ("fiscal_year,price\nFY24,25\n", "fiscal_year"),
])
def test_price_file_errors(tmp_path, text, message):
    path = tmp_path / "p.csv"
    path.write_text(text)
    with pytest.raises(PriceFileError, match=message):
        load_prices(path)


def test_latest_price_after_split(export):
    prices = ("fiscal_year,price,currency,source,retrieved,fx_rate,split_since_report\n"
              "latest,10,USD,test,2025-03-01,,2\n")
    _, values = export(prices)
    assert rows(values["Valuation"])["P/E"][4].value == pytest.approx(20 / 1.25)


def evaluate(formula, cells=None):
    cells = cells or {}
    return Evaluator(lambda sheet, row, col: cells.get((row, col))).evaluate(formula, "S")


@pytest.mark.parametrize(("formula", "expected"), [
    ("=1+2*3", 7), ("=-2^2", 4), ("=2^3^2", 64), ("=(1+2)&\"x\"", "3x"),
    ("=IF(1>2,\"a\",\"b\")", "b"), ("=IFERROR(1/0,\"\")", ""),
    ("=COUNT(A1,B1)", 1), ("=A1+B1", 5), ("=N(B1)", 0), ("=AVERAGE(A1:B1)", 5),
    ("=B1=\"\"", True), ("=B1=0", True), ("=MAX(0,-3)", 0), ("=ROUND(2.345,2)", 2.35),
    ("=PRODUCT(A1:C1)", 50), ("=AND(A1>0,C1<0)", False), ("=TEXT(5,\"0.0\")", "5.0"),
    # Excel semantics that are easy to get wrong
    ("=AVERAGE(B1,A1)", 5), ("=SUM(D1)", 0), ("=ROUND(1.005,2)", 1.01),
    ("=TEXT(2.5,\"0\")", "3"), ("=\"v\"&(0.1+0.2)", "v0.3"), ("=IF(1,B1)", 0),
    ("=COUNT(E1,A1)", 1),
])
def test_evaluator(formula, expected):
    cells = {(1, 1): 5, (1, 3): 10, (1, 4): "text", (1, 5): XLError("#N/A")}
    result = evaluate(formula, cells)
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        assert result == pytest.approx(expected)
    else:
        assert result == expected


def test_evaluator_errors():
    err = evaluate("=1/0")
    assert isinstance(err, XLError) and err.code == "#DIV/0!"
    assert evaluate("=\"a\"+1").code == "#VALUE!"


def test_summary_shows_net_gearing_and_eps(export):
    prices = "fiscal_year,price,currency,source,retrieved\nlatest,30,USD,test,2025-03-01\n"
    _, values = export(prices)
    summary = {r[0].value: r[1].value for r in values["Summary"].iter_rows(min_row=4)
               if r[0].value}
    assert summary["Net gearing"] == pytest.approx((635 - 150) / 1000)
    assert summary["Diluted EPS"] == 1.25
    assert summary["P/E (FY2024 earnings)"] == pytest.approx(30 / 1.25)


def test_share_count_from_net_income_and_eps(export):
    prices = "fiscal_year,price,currency,source,retrieved\n2024,25,USD,test,2025-01-02\n"
    _, values = export(prices, shares=None)
    cf = rows(values["Cash flow"])
    assert cf["Diluted shares (millions)"][3].value == pytest.approx(200 / 1e6 / 1.25)
    assert cf["Diluted shares (millions)"][3].data_type == "n"
    assert rows(values["Valuation"])["Market capitalisation"][3].value == \
        pytest.approx(25 * 200 / 1e6 / 1.25)
    assert any("net income / diluted EPS" in str(c.value) for c in values["Sources"]["A"])


def test_price_template_round_trip(tmp_path, export):
    export()
    path = write_price_template(export.con, export.company, tmp_path / "p" / "TEST.csv")
    lines = path.read_text().splitlines()
    assert lines[0] == "sep=,"
    assert lines[2].startswith("2023,2023-12-31,,USD")
    assert lines[-1].startswith("latest,")
    assert all(p["price"] is None for p in load_prices(path).values())
    path.write_text(path.read_text().replace("2024,2024-12-31,,", "2024,2024-12-31,25,"))
    assert load_prices(path)["2024"]["price"] == 25.0
    with pytest.raises(FileExistsError):
        write_price_template(export.con, export.company, path)


# KONE's Q4 2024 bulletin: 529,395,860 shares less 11,867,752 treasury shares, a price of EUR 47.00
# and a market cap of EUR 24,324 million. With the average count it would be 24,300.
def test_market_cap_uses_shares_outstanding_kone_2024(export):
    prices = "fiscal_year,price,currency,source,retrieved\n2024,47.00,USD,test,2025-01-02\n"
    cover = [edgar_fact(517_528_108, "2025-01-31", A24, FILED24)]
    _, values = export(prices, shares=flow(515e6, 517.0e6),
                       dei={"EntityCommonStockSharesOutstanding": {"units": {"shares": cover}}})
    cf = rows(values["Cash flow"])
    assert cf["Shares outstanding (millions)"][3].value == \
        pytest.approx(517.528108)
    assert rows(values["Valuation"])["Market capitalisation"][3].value == \
        pytest.approx(24_324, abs=0.5)


# KONE 31 Dec 2024, MEUR, from the consolidated statement of financial position and
# note 5.4 of KONE's Annual Review 2024 (filings.xbrl.org/2138001CNF45JP5XZK38/2024-12-31/
# ESEF/FI/1/KONE-2024-12-31-en): loans 700.5 non-current and 145.1 current (leases
# included), employee benefits 141.4 (liability) and 15.0 (asset), deposits and loan
# receivables 1,223.0, cash 576.0, total equity 2,893.1. KONE reports interest-bearing
# net debt of -831.2 and gearing of -28.7%.
KONE_2024 = {"NoncurrentFinancialLiabilities": 700.5, "OtherCurrentFinancialLiabilities": 145.1,
             "NoncurrentRecognisedLiabilitiesDefinedBenefitPlan": 141.4,
             "RecognisedAssetsDefinedBenefitPlan": 15.0, "OtherCurrentFinancialAssets": 1223.0}


def test_net_debt_and_adjusted_net_debt_kone_2024(export):
    _, values = export(
        LongTermDebtNoncurrent=None, LongTermDebtCurrent=None, CommercialPaper=None,
        CashAndCashEquivalentsAtCarryingValue=balance(1, 576.0e6),
        StockholdersEquity=balance(1, 2893.1e6), LiabilitiesCurrent=balance(1, 5275.9e6),
        ifrs={tag: balance(1, v * 1e6) for tag, v in KONE_2024.items()})
    bal, ratios = rows(values["Balance sheet"]), rows(values["Ratios"])
    assert bal["Interest-bearing debt"][3].value == pytest.approx(845.6)
    # deposits count as cash; only the pensions make the difference
    assert bal["Net debt"][3].value == pytest.approx(845.6 - 576.0 - 1223.0)
    assert rows(values["Valuation"])["Net debt"][3].value == pytest.approx(845.6 - 576.0 - 1223.0)
    adjusted = bal["Adjusted net debt"][3].value
    assert adjusted == pytest.approx(700.5 + 145.1 + 141.4 - 15.0 - 576.0 - 1223.0)  # -827.0
    # KONE also nets non-current loans receivable of 4.4 (note 5.4), which its filing
    # does not tag, so the workbook is 4.2 above the reported -831.2.
    assert abs(adjusted - -831.2) < 4.4 + 0.2
    assert ratios["Net gearing, adjusted net debt"][3].value == pytest.approx(-0.286, abs=0.001)


def test_pension_surplus_is_not_subtracted(export):
    # Nokia 31 Dec 2024 (EUR millions, Nokia's ESEF annual report): defined-benefit
    # assets 6,932 exceed liabilities of 2,083; current financial investments 1,661.
    _, values = export(ifrs={
        "NoncurrentRecognisedLiabilitiesDefinedBenefitPlan": balance(1, 2083e6),
        "NoncurrentRecognisedAssetsDefinedBenefitPlan": balance(1, 6932e6),
        "CurrentInvestments": balance(1, 1661e6)})
    adjusted = rows(values["Balance sheet"])["Adjusted net debt"][3].value
    assert adjusted == pytest.approx((550 + 60 + 25 - 150) / 1e6 - 1661)


def test_us_filer_has_no_adjustments(export):
    _, values = export()
    bal = rows(values["Balance sheet"])
    assert bal["Net debt"][3].value == pytest.approx((550 + 60 + 25 - 150) / 1e6)
    assert not any("pension" in str(k) or "deposits" in str(k) for k in bal)
    # it would repeat net debt in every column
    assert "Adjusted net debt" not in bal
    for sheet in ("Ratios", "Ratio definitions"):
        assert not any("djusted net debt" in str(k) for k in rows(values[sheet]))


def test_debt_formula_sums_the_components_shown(export):
    wb, values = export()
    formula = rows(wb["Balance sheet"])["Interest-bearing debt"][3].value
    assert "SUM(" in formula
    parts = [r[3].value for k, r in rows(values["Balance sheet"]).items()
             if k.startswith("of which")]
    assert sum(parts) == pytest.approx(635 / 1e6) and len(parts) == 3


def test_ratios_blank_when_equity_is_negative(export):
    # a loss on negative equity must not look like a positive return
    prices = "fiscal_year,price,currency,source,retrieved\n2024,25,USD,test,2025-01-02\n"
    _, values = export(prices, NetIncomeLoss=flow(-60, -50), StockholdersEquity=balance(-80, -100))
    r, v = rows(values["Ratios"]), rows(values["Valuation"])
    for name in ("Return on equity (ROE)", "Return on investment (ROI)", "Net gearing",
                 "Liabilities to equity"):
        assert r[name][3].value in ("", None), name
    assert v["P/B"][3].value in ("", None)
    assert "equity ≤ 0 (P/B left blank)" in missing_row(values)[1]


def test_net_debt_to_ebitda_blank_when_ebitda_is_negative(export):
    # Kempower 2024: net cash and negative EBITDA used to give a positive multiple
    _, values = export(OperatingIncomeLoss=flow(-90, -100))
    assert rows(values["Valuation"])["Net debt / EBITDA"][3].value in ("", None)


def test_equity_of_owners_from_total_equity(export):
    tag = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    _, values = export(StockholdersEquity=None, MinorityInterest=balance(0, 100),
                       **{tag: balance(800, 1000)})
    bal = rows(values["Balance sheet"])
    assert bal["Equity, owners of parent"][2].value == pytest.approx(800 / 1e6)
    assert bal["Equity, owners of parent"][3].value == pytest.approx(900 / 1e6)
    assert any("Equity of owners of the parent is not tagged" in str(c.value)
               for c in values["Sources"]["A"])


def test_missing_inventories_leave_the_quick_ratio_blank(export):
    _, values = export(InventoryNet=None)
    assert rows(values["Ratios"])["Quick ratio"][3].value in ("", None)


def test_negative_outflow_is_shown_positive(export):
    # Electrolux Professional 2025 tags capital expenditure as -306
    _, values = export(PaymentsToAcquirePropertyPlantAndEquipment=flow(70, -80))
    assert rows(values["Cash flow"])["Free cash flow"][3].value == pytest.approx(200 / 1e6)


def test_shareholder_yield_needs_dividends(export):
    prices = "fiscal_year,price,currency,source,retrieved\n2024,25,USD,test,2025-01-02\n"
    _, values = export(prices, PaymentsOfDividends=None)
    assert rows(values["Valuation"])["Shareholder yield"][3].value in ("", None)


@pytest.mark.parametrize(("eps", "after", "expected"), [
    (4.0, 1.003, 4), (1.05, 0.11, 10), (0.17, 0.04, 4), (0.40, 4.0, 1 / 10),
    (4.0, 3.6, 1), (0.02, 0.01, 1), (2.0, -1.0, 1), (12.97, 3.28, 4),
    (0.05, 0.04, 1), (3.0, 2.0, 1.5),
])
def test_split_step(eps, after, expected):
    assert split_step(eps, after) == pytest.approx(expected)


def missing_row(values):
    val = values["Valuation"]
    last = max(r[0].row for r in val.iter_rows() if r[0].value == "PEG")
    label, _, *texts = (c.value or "" for c in val[last + 2])
    assert (label == "Missing inputs (why a value is blank)") == any(
        text for text, column in zip(texts, "CDEFGHIJKLM")
        if not val.column_dimensions[column].hidden)
    return texts


def test_missing_inputs_name_what_is_blank(export):
    _, values = export()  # no prices at all
    notes = missing_row(values)
    assert notes[0] == "no year-end share price"
    assert notes[2] == "no latest share price"
    summary = [c.value for c in values["Summary"]["A"] if isinstance(c.value, str)]
    assert ("No latest share price: type it in the prices file and make the workbook again."
            in summary)


def test_missing_inputs_follow_the_data(export):
    prices = ("fiscal_year,price,currency,source,retrieved\n2023,20,USD,t,2024-01-02\n"
              "2024,25,EUR,t,2025-01-02\nlatest,30,USD,t,2025-03-01\n")
    _, values = export(prices, DepreciationDepletionAndAmortization=None,
                       eps=flow(4.0, -1.0, restated23=1.0))
    fy23, fy24, latest = missing_row(values)
    no_ebitda = "the program could not read depreciation from the report (EBITDA, EV/EBITDA)"
    assert fy23 == no_ebitda
    assert fy24 == f"no FX rate for the EUR price; EPS ≤ 0 (P/E left blank); {no_ebitda}"
    assert no_ebitda in latest
    assert latest.startswith("EPS ≤ 0")


def test_nothing_missing_gives_no_note(export, tmp_path):
    prices = ("fiscal_year,price,currency,source,retrieved\n2023,20,USD,t,2024-01-02\n"
              "2024,25,USD,t,2025-01-02\nlatest,30,USD,t,2025-03-01\n")
    _, values = export(prices)
    assert missing_row(values) == ["", "", ""]
    missing = {}
    (tmp_path / "p.csv").write_text(prices)
    export_company(export.con, export.company, tmp_path / "again.xlsx",
                   prices_csv=tmp_path / "p.csv", missing=missing)
    assert missing == {}


def test_company_specific_debt_tag_is_named(tmp_path, xbrl_json_payload):
    # Neste tags its borrowings only with its own concepts (ESEF annual report 2024)
    tag = "NES:NonCurrentPortionOfNonCurrentBondsIssuedLongtermBorrowingsAndNonCurrentLeaseLiabilities"
    xbrl_json_payload["facts"]["x1"] = {"value": "4362000000", "dimensions": {
        "concept": tag, "entity": "scheme:LEI", "period": "2025-01-01T00:00:00",
        "unit": "iso4217:EUR"}}
    con = init_db(":memory:")
    company = Company(company_id="lei:X", name="Test Oyj", lei="X")
    upsert_company(con, company)
    upsert_rows(con, annual_rows(xbrl_json_facts(xbrl_json_payload, "esef:x",
                                                 date(2025, 3, 1)), "lei:X", "esef"))
    missing = {}
    export_company(con, company, tmp_path / "t.xlsx", missing=missing)
    assert f"debt is tagged with a tag that is not mapped ({tag})" in missing["2024"]
    assert "no cash figure" in missing["2024"]
    bal = rows(load_workbook(tmp_path / "t.xlsx", data_only=True)["Balance sheet"])
    assert bal["Interest-bearing debt"][2].value in (None, "")  # never used as debt


def test_price_date_is_a_real_date(export):
    # TEXT(date, "yyyy-mm-dd") would show wrongly in a Finnish Excel ("vvvv-kk-pp")
    prices = "fiscal_year,price,currency,source,retrieved\nlatest,30,USD,test,2025-03-01\n"
    wb, values = export(prices)
    assert rows(values["Summary"], 0)["Price date"][1].value == datetime(2025, 3, 1)
    assert not any("TEXT(" in str(c.value) for ws in wb for r in ws.iter_rows() for c in r)


def test_finnish_is_only_in_its_own_column(export):
    _, values = export(PRICED)
    terms = {fi for _, _, fi, _ in [*INCOME_ROWS, *BALANCE_ROWS, *CASHFLOW_ROWS]}
    terms |= {ratio.fi for ratio in [*RATIO_LIST, *VALUATION_LIST]}
    terms -= {"", *(ratio.en for ratio in [*RATIO_LIST, *VALUATION_LIST])}
    for sheet in values:
        headings = [c.value for c in sheet[4]]
        if sheet.title in FINNISH:
            assert headings[1] == FINNISH[sheet.title]
        own = {2, 4} if sheet.title == "Ratio definitions" else {2} if sheet.title in FINNISH else {}
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.column not in own:
                    text = cell.value
                    assert not set(text) & set("äöÄÖ") and text not in {"Suomeksi", *terms}, (
                        sheet.title, cell.coordinate, text)


def test_every_statement_row_keeps_its_finnish_term(export):
    _, values = export()
    for sheet, table in (("Income statement", INCOME_ROWS), ("Balance sheet", BALANCE_ROWS),
                         ("Cash flow", CASHFLOW_ROWS)):
        shown = {r[0].value: r[1].value for r in values[sheet].iter_rows(min_row=5)}
        expected = {en: fi or None for _, en, fi, _ in table if en in shown}
        assert expected == {en: shown[en] for en in expected} and len(expected) > 8
    for sheet, ratios in (("Ratios", RATIO_LIST), ("Valuation", VALUATION_LIST)):
        shown = {r[0].value: r[1].value for r in values[sheet].iter_rows(min_row=5)}
        assert all(shown[x.en] == (x.fi or None) for x in ratios if x.en in shown)


def test_only_warnings_are_red(export):
    wb, _ = export(PRICED)
    formats = {c.number_format for ws in wb for r in ws.iter_rows() for c in r}
    assert not [f for f in formats if "[" in f]


def test_the_sources_sheet_has_readable_names(export):
    _, values = export()
    sheet = values["Sources"]
    header = next(r for r in sheet.iter_rows() if r[0].value == "Fiscal year")
    assert [c.value for c in header] == ["Fiscal year", "Period end", "Item", "Value", "Unit",
                                         "Filing", "Form", "Filed", "XBRL tag"]
    items = {sheet.cell(r, 3).value for r in range(header[0].row + 1, sheet.max_row + 1)} - {None}
    assert {"Cost of revenue", "Diluted EPS as shown in next year's report",
            "Diluted shares"} <= items
    assert not [i for i in items if "_" in i]
    named = item_names()
    assert not [item for item in [*ITEMS, *DEBT_ITEMS] if item not in named]


def test_the_split_rows_are_folded_but_drawn(export, tmp_path):
    wb, _ = export()
    sheet = wb["Cash flow"]
    folded = {r[0].value for r in sheet.iter_rows(min_row=5)
              if sheet.row_dimensions[r[0].row].hidden}
    assert folded == {"Diluted EPS as shown in next year's report",
                      "Share split before next year's report",
                      "Share-split factor (today's shares per share then)",
                      "Period as written in the charts"}
    with zipfile.ZipFile(tmp_path / "t.xlsx") as z:  # Excel leaves out hidden cells if it is there
        assert not [n for n in z.namelist() if "charts/chart" in n and b"plotVisOnly" in z.read(n)]


def test_rows_that_are_blank_in_every_column_are_named(export):
    _, values = export(OperatingIncomeLoss=None)
    def note(sheet):
        return next((c.value for c in values[sheet]["A"]
                     if str(c.value).startswith("Blank in every column")), None)

    assert note("Income statement") == (
        "Blank in every column (the reports have no figure that the program can use): "
        "Operating income (EBIT), EBITDA.")
    assert "Operating margin" in note("Ratios") and note("Balance sheet") is None


def test_all_figures_without_operating_income_are_listed(export):
    _, values = export(PRICED + "latest,30,USD,t,2025-03-01\n", OperatingIncomeLoss=None)
    _, fy24, latest = missing_row(values)
    assert fy24 == latest == ("the program could not read operating income from the report (EBITDA, EV/EBITDA, EV/EBIT, "
                              "operating margin, interest coverage)")
    summary = values["Summary"]
    assert [r[3].value for r in summary.iter_rows()].count("No data") == 4
    notes = [c.value for c in summary["A"]]
    assert "Blank because: the program could not read operating income from the report (EBITDA, EV/EBITDA)." in notes
    assert ("A flag is a reason to look closer, not a verdict. No data = this check could not be "
            "done.") in notes


def test_blank_roi_has_a_reason(export):
    _, values = export(InterestExpense=None)  # as Apple since 2024
    assert missing_row(values)[2] == ("no latest share price; the program could not read interest expense from the report "
                                      "(ROI, interest coverage)")


def test_the_summary_starts_with_the_figures(export):
    _, values = export()
    assert [c.value for c in values["Summary"]["A"][:5]] == [
        "Test Corp",
        f"TEST  ·  Fiscal year 2024 to 2024-12-31  ·  10-K filed {FILED24}  ·  USD millions",
        None, "Key figures FY2024", "Revenue"]


def test_years_without_a_price_are_folded(export):
    def folded(sheet):
        # openpyxl keeps columns that look the same as one
        return [c for d in sheet.column_dimensions.values() if d.hidden
                for c in range(d.min, d.max + 1)]

    wb, _ = export(PRICED)  # 2024 has a price, 2023 has not
    sheet = wb["Valuation"]
    assert folded(sheet) == [3] and sheet.column_dimensions["C"].outlineLevel == 1
    assert sheet.column_dimensions["D"].collapsed  # the + button
    assert "Years without a price are folded" in sheet["A2"].value
    assert folded(export()[0]["Valuation"]) == [3, 4]  # never the latest one
    wb, _ = export(PRICED + "2023,20,USD,test,2024-01-02\n")
    assert folded(wb["Valuation"]) == [] and "folded" not in wb["Valuation"]["A2"].value


def test_a_row_that_is_always_blank_is_left_out(export):
    _, values = export(PRICED)  # no quarterly reports, so no dividend of the newest quarter
    for sheet in ("Valuation", "Ratio definitions"):
        assert not any(str(k).startswith("Dividend yield, newest") for k in rows(values[sheet]))
    assert not any(str(k).startswith("LTM") for k in rows(values["Ratio definitions"]))


# The 2024 figures of `payload`, worked out by hand. Debt 550 + 60 + 25 = 635, net debt 635 - 150 =
# 485, EBITDA 260 + 50 = 310, FCF 280 - 80 = 200, market cap 25 x 160 = 4,000, EV 4,000 + 485 =
# 4,485. In 2023: EBITDA 240, debt 570.
def test_every_ratio_by_hand(export):
    _, values = export(PRICED, shares=flow(37.5, 160))
    r, v = rows(values["Ratios"]), rows(values["Valuation"])
    expected = {
        "Gross margin": 500 / 1200, "EBITDA margin": 310 / 1200, "Operating margin": 260 / 1200,
        "Net margin": 200 / 1200, "Return on equity (ROE)": 200 / 900,
        "Return on assets (ROA)": 200 / 2200,
        "Return on investment (ROI)": (248 + 12) / ((1000 + 635 + 800 + 570) / 2),
        "Current ratio": 500 / 400, "Quick ratio": 410 / 400, "Equity ratio": 1000 / 2400,
        "Debt ratio": 1400 / 2400, "Liabilities to equity": 1.4, "Net gearing": 0.485,
        "Revenue growth": 0.2,
        "EBITDA growth": 310 / 240 - 1, "Net income growth": 200 / 150 - 1,
        "Total assets growth": 0.2,
    }
    valuation = {
        "Share price": 25, "Market capitalisation": 4000 / 1e6, "Net debt": 485 / 1e6,
        "Enterprise value (EV)": 4485 / 1e6, "Diluted EPS": 1.25, "P/E": 20, "P/B": 4,
        "P/S": 4000 / 1200, "EV/EBITDA": 4485 / 310, "EV/EBIT": 4485 / 260,
        "EV/Sales": 4485 / 1200, "Earnings yield": 0.05, "Dividend yield": 0.01,
        "Payout ratio": 0.2, "FCF yield": 0.05, "Shareholder yield": 0.025,
        "Cash conversion": 1.0, "Interest coverage": 260 / 12, "Net debt / EBITDA": 485 / 310,
        "EPS growth": 0.25, "DPS growth": 0.25,  # 4:1 split: 4.00 -> 1.00 and 0.80 -> 0.20
    }
    for table, wanted in ((r, expected), (v, valuation)):
        for name, value in wanted.items():
            assert table[name][3].value == pytest.approx(value), name
    # nothing is left out of this test but the five-year figures, tested below, the adjusted
    # net debt, tested with KONE, and the newest quarter's dividend, in test_ltm.py
    tested = {*expected, *valuation, "EPS CAGR (5 years)", "PEG",
              "Net gearing, adjusted net debt", "Dividend yield, newest quarter × 4"}
    assert {ratio.en for ratio in [*RATIO_LIST, *VALUATION_LIST]} == tested


def test_five_year_growth_and_peg(tmp_path):
    eps = dict(zip(range(2019, 2025), (1.0, 1.1, 0.9, 1.5, 2.0, 2.49)))
    facts = {"Revenues": ("USD", dict.fromkeys(eps, 100)), "EarningsPerShareDiluted":
             ("USD/shares", eps)}
    payload_ = {"cik": 1, "facts": {"us-gaap": {tag: {"units": {unit: [
        edgar_fact(v, f"{y}-12-31", f"0000000001-{y - 1999}-000001", f"{y + 1}-02-01",
                   start=f"{y}-01-01") for y, v in years.items()]}}
        for tag, (unit, years) in facts.items()}}}
    con, company = init_db(":memory:"), Company("cik:1", "Test", cik="1")
    upsert_company(con, company)
    upsert_rows(con, normalize_edgar(payload_, "cik:1"))
    (tmp_path / "p.csv").write_text(PRICED)
    path = export_company(con, company, tmp_path / "t.xlsx", prices_csv=tmp_path / "p.csv")
    v = rows(load_workbook(path, data_only=True)["Valuation"])
    growth = 2.49 ** (1 / 5) - 1  # about 20% a year
    assert v["EPS CAGR (5 years)"][7].value == pytest.approx(growth)
    assert v["PEG"][7].value == pytest.approx(25 / 2.49 / (growth * 100))
    assert v["EPS CAGR (5 years)"][6].value in ("", None)  # 2023: only five years


def test_split_without_exchange_rate_is_blank(export):
    # `ifrsflow fetch` writes such a row, and it used to stop the export
    header = "fiscal_year,price,currency,source,retrieved,fx_rate,split_since_report\n"
    _, values = export(header + "latest,10,EUR,test,2025-03-01,,4\n")
    assert rows(values["Market data"])["Latest"][7].value in ("", None)
    _, values = export(header + "latest,10,EUR,test,2025-03-01,1.1,4\n")
    assert rows(values["Market data"])["Latest"][7].value == pytest.approx(44)


def test_pence_typed_into_the_workbook_are_not_pounds():
    cells = {("S", 1, 1): "GBp"}
    result = Evaluator(lambda *a: cells.get(a)).evaluate('=IF(EXACT(A1,"GBP"),1,0)', "S")
    assert result == 0  # Excel's = would ignore the case


def test_costs_tagged_as_negative(export):
    _, values = export(CostOfRevenue=flow(-600, -700),
                       DepreciationDepletionAndAmortization=flow(-40, -50))
    r = rows(values["Ratios"])
    assert r["Gross margin"][3].value == pytest.approx(500 / 1200)
    assert r["EBITDA margin"][3].value == pytest.approx(310 / 1200)


def test_total_equity_includes_the_minority(export):
    _, values = export(MinorityInterest=balance(100, 200), Liabilities=None)
    bal = rows(values["Balance sheet"])
    assert bal["Total equity (incl. NCI)"][3].value == pytest.approx(1200 / 1e6)
    assert bal["Equity, owners of parent"][3].value == pytest.approx(1000 / 1e6)
    assert bal["Total liabilities"][3].value == pytest.approx(1200 / 1e6)


def test_long_text_in_a_formula_is_shortened(export):
    # Excel refuses a file with more than 255 characters of text in one formula constant
    tag = "x:Noncurrent" + "Very" * 60 + "LongDebtTag"
    export()
    data = load_company(export.con, "cik:1", 10)
    data.debt[2024].problem = f"debt is tagged with a tag that is not mapped ({tag})"
    book = Book.__new__(Book)
    book.rows = {s: {} for s in SHEETS}
    book.rows["Market data"]["2024"] = 6
    ctx = type("C", (), {"r": staticmethod(lambda key: "A1"), "buybacks_unknown": True,
                         "common_equity": staticmethod(lambda: "A1")})
    formula = missing_inputs(book, data, ctx, "2024", 2024)
    assert max(len(text) for text in re.findall(r'"([^"]*)"', formula)) <= 255


def test_gross_profit_is_not_built_for_ifrs(tmp_path, xbrl_json_payload):
    # Equinor's cost of sales is purchases only: revenue less that is no gross profit
    period = xbrl_json_payload["facts"]["f1"]["dimensions"]
    xbrl_json_payload["facts"]["c"] = {"value": "900", "dimensions": {
        **period, "concept": "ifrs-full:CostOfSales"}}
    con, company = init_db(":memory:"), Company("lei:X", "Euro Oyj", lei="X")
    upsert_company(con, company)
    upsert_rows(con, annual_rows(xbrl_json_facts(xbrl_json_payload, "esef:x", date(2025, 3, 1)),
                                 "lei:X", "esef"))
    path = export_company(con, company, tmp_path / "x.xlsx")
    income = rows(load_workbook(path, data_only=True)["Income statement"])
    assert income["Cost of revenue"][-1].value == pytest.approx(900 / 1e6)
    assert income["Gross profit"][-1].value in ("", None)


def test_text_that_looks_like_a_formula(export):
    _, values = export("fiscal_year,price,currency,source,retrieved\n"
                       "2024,25,USD,=foo bar,2025-01-02\nlatest,30,USD,{=1+1},2025-03-01\n")
    market = rows(values["Market data"])
    assert market[2024][4].value == "=foo bar" and market["Latest"][4].value == "{=1+1}"


# The report for 2024 changes the revenue of 2023, and of 2022 if asked
def restated_company(change_first_year):
    own = [edgar_fact(v, f"{y}-12-31", f"0000000001-{y - 1999}-000001", f"{y + 1}-02-01",
                      start=f"{y}-01-01") for y, v in ((2022, 1000), (2023, 1100), (2024, 900))]
    later = [edgar_fact(v, f"{y}-12-31", "0000000001-25-000001", "2025-02-01",
                        start=f"{y}-01-01")
             for y, v in ((2022, 800), (2023, 880))[0 if change_first_year else 1:]]
    con = init_db(":memory:")
    upsert_company(con, Company("cik:1", "Test", cik="1"))
    upsert_rows(con, normalize_edgar({"cik": 1, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": own + later}}}}}, "cik:1"))
    return con


def test_restated_years_are_noted(tmp_path):
    con = restated_company(change_first_year=False)
    (note,) = load_company(con, "cik:1", 10).restated
    assert note.startswith("Revenue was changed in a later report for FY2023 (−20.0%).")
    assert "not comparable in FY2023" in note and "FY2024" not in note
    path = export_company(con, Company("cik:1", "Test", cik="1"), tmp_path / "t.xlsx")
    for sheet in ("Ratios", "Sources"):
        column = [c.value for c in load_workbook(path)[sheet]["A"]]
        assert f"Note: {note}" in column


def test_years_restated_alike_stay_comparable():
    (note,) = load_company(restated_company(change_first_year=True), "cik:1", 10).restated
    assert "FY2022 (−20.0%), FY2023 (−20.0%)" in note and "not comparable" not in note


def test_nothing_restated_gives_no_note(export):
    export()
    assert load_company(export.con, "cik:1", 10).restated == []


interim_workbook = test_ltm.workbook  # a company with a 10-Q after its last annual report


def change_interim(monkeypatch, **changed):
    original = test_ltm.last_twelve_months
    monkeypatch.setattr(test_ltm, "last_twelve_months",
                        lambda *args: replace(original(*args), **changed))


@pytest.mark.parametrize(("price_date", "used"), [
    ("2024-11-01", True), ("2024-12-01", True),  # the 10-Q with the new shares: 2024-11-01
    ("2024-10-31", False), ("", False)])
def test_a_price_from_before_the_split_is_not_used(interim_workbook, price_date, used):
    wb = interim_workbook(test_ltm.payload(split=10), f"latest,3,USD,t,{price_date},")
    pe = test_ltm.row(wb["Valuation"], "P/E")[4]
    reason = ("the latest price may be from before the 10-for-1 share split: it needs a date of "
              "2024-11-01 or later")
    said = any(reason in str(c.value) for c in wb["Summary"]["A"])
    assert (pe == pytest.approx(30 / 1.8) and not said) if used else (pe in ("", None) and said)
    assert "no latest share price" not in str([c.value for c in wb["Summary"]["A"]])


def test_a_typed_split_is_not_used_when_the_reports_are_unclear(interim_workbook, monkeypatch):
    change_interim(monkeypatch, split=None)
    wb = interim_workbook(test_ltm.payload(), "latest,3,USD,t,2024-12-01,10")
    assert test_ltm.row(wb["Valuation"], "P/E")[4] in ("", None)
    assert any("the reports do not show whether they already count the split typed on the Market "
               "data sheet" in str(c.value) for c in wb["Summary"]["A"])
    wb = interim_workbook(test_ltm.payload(), "latest,30,USD,t,2024-12-01,")  # nothing typed
    assert test_ltm.row(wb["Valuation"], "P/E")[4] == pytest.approx(30 / 1.8)


# Each period has a column of its own on the Last 12 months sheet
def test_the_months_five_years_ago_without_last_years(interim_workbook, monkeypatch):
    company = test_ltm.last_twelve_months(test_ltm.payload(), "cik:1")
    rows = [{**r, "period": "LTM-5"} if r["period"] == test_ltm.PRIOR else r for r in company.rows]
    change_interim(monkeypatch, rows=rows)
    wb = interim_workbook(test_ltm.payload())
    assert len([c for c in wb["Last 12 months"][4] if c.value]) == 9  # the item and two periods
    assert test_ltm.row(wb["Income statement"], "Revenue")[4:6] == pytest.approx([1300, 1060])


def test_a_price_in_another_currency_names_the_file(export, tmp_path):
    _, values = export("fiscal_year,price,currency\nlatest,30,EUR\n")
    note = next(c.value for c in values["Summary"]["A"] if "fx_rate" in str(c.value))
    assert note.startswith("The latest price is in EUR, the report in USD: type the exchange rate "
                           "(fx_rate, 1 EUR in USD) in ")
    assert "prices.csv and make the workbook again." in note


def test_net_debt_is_defined_once(export):
    _, values = export()
    names = [c.value for c in values["Ratio definitions"]["A"]]
    assert names.count("Net debt") == 1


def test_formulas_keep_to_the_limits_of_excel(export):
    for prices in (None, PRICED + "latest,30,USD,t,2025-03-01\n"):
        for sheet in export(prices, OperatingIncomeLoss=None)[0]:
            for row in sheet.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str) and cell.value.startswith("="):
                        assert "TEXT(" not in cell.value
                        assert all(len(text) <= 255 for text in cell.value.split('"')[1::2])
