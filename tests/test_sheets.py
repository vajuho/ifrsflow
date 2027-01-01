from __future__ import annotations

import re
from datetime import date
from types import SimpleNamespace

import pytest
import test_ltm
from conftest import chart_places
from test_ltm import FILED, payload, row

from ifrsflow import cli
from ifrsflow.http import ConfigError
from ifrsflow.sheets.gaps import reason
from ifrsflow.sheets.summary import _age_warnings

workbook = test_ltm.workbook


def texts(sheet):
    return [str(r[0].value) for r in sheet.iter_rows() if r[0].value]


def starting(sheet, text):
    return next((r[0] for r in sheet.iter_rows() if str(r[0].value).startswith(text)), None)


def balances(monkeypatch, **values):
    for tag, figures in values.items():
        monkeypatch.setitem(test_ltm.BALANCES, tag, figures)


# The 10-Q shows other figures for last year's months than the 10-Q of last year did
def restated_payload():
    data = payload()
    for fact in data["facts"]["us-gaap"]["Revenues"]["units"]["USD"]:
        if fact["accn"] == FILED["Q24"][0] and fact["start"] == "2023-01-01":
            fact["val"] *= 0.8
    return data


def test_blank_revenue_is_named_with_the_true_reason(workbook):
    wb = workbook(restated_payload())
    assert starting(wb["Summary"], "Blank because").value.startswith(
        "Blank because: the company has since restated last year's months, but not the full year "
        "(revenue LTM 9/2024, net margin)")
    missing = row(wb["Valuation"], "Missing inputs (why a value is blank)")
    assert any("restated last year's months" in str(text) for text in missing)


def test_a_chart_that_ends_earlier_says_so(workbook):
    titles = chart_places(workbook(restated_payload())["Summary"])
    assert "Revenue and net income (USD m, to FY2023)" in titles
    assert "Net income and free cash flow (USD m)" in titles


def test_loans_have_their_full_names_in_the_last_twelve_months(workbook):
    labels = texts(workbook(payload())["Last 12 months"])
    assert "Non-current borrowings" in labels or "Long-term debt" in " ".join(labels)
    assert not any(label.strip().startswith("of which") for label in labels)


@pytest.mark.parametrize("debt, trend", [(500, "Stable"), (1000, "Weakening")])
def test_the_net_debt_trend_is_measured_against_total_assets(workbook, monkeypatch, debt, trend):
    balances(monkeypatch, LongTermDebtNoncurrent=(300, 300, 300, debt))
    sheet = workbook(payload())["Summary"]
    assert row(sheet, "Net debt")[4] == trend
    assert "net debt 5% of total assets" in starting(sheet, "Total change").value


def test_old_figures_get_one_line(workbook):
    sheet = workbook(payload(), today=date(2025, 12, 31),
                     newer_report="10-Q filed 2025-11-01")["Summary"]
    old, = [text for text in texts(sheet) if "months old" in text]
    assert old == ("A newer report is out (10-Q filed 2025-11-01), but its figures are not in SEC's "
                   "data. The figures here are 15 months old. P/E may be far off: look up the newest "
                   "EPS.")


# Annual figures: over 16 months old means that a whole year is missing
@pytest.mark.parametrize("end, why", [
    (date(2025, 12, 31), "12 months old, as the data source has annual reports only."),
    (date(2022, 12, 31), "48 months old, as newer annual reports are missing from the data source."),
])
def test_why_annual_figures_are_old(end, why):
    data = SimpleNamespace(newest=1, year_end={1: end}, ltm={}, has_interim=False, newer_report=None,
                           ltm_problem=None, reports_on=None)
    assert _age_warnings(data, date(2026, 12, 31), ["P/E"])[0] == (
        f"Old figures: they are {why} P/E may be far off: look up the newest EPS.")


def test_the_currency_and_a_known_adr(workbook):
    data = payload()
    for tag in data["facts"]["us-gaap"].values():
        for fact in (fact for facts in tag["units"].values() for fact in facts):
            fact["form"] = fact["form"].replace("10-K", "20-F")
    sheet = workbook(data, price="latest,30,USD,t,2024-12-01,,5")["Summary"]
    assert row(sheet, "Share price (USD)")[1] == 6
    note = starting(sheet, "The price is that of an ADR")
    assert note and note.font.color.rgb != "FF9C2A00" and not note.font.bold


def test_without_a_price_only_known_figures_are_shown(workbook):
    sheet = workbook(payload(), price="2023,,,,,,")["Summary"]
    labels = texts(sheet)
    assert row(sheet, "Diluted EPS")[1] == pytest.approx(1.8)
    assert not {"Price date", "Market cap", "EV", "P/E (last 12 months)", "FCF yield"} & {*labels}
    assert starting(sheet, "No latest share price")


def test_a_bank_has_no_sheet_or_rows_that_never_apply(workbook, monkeypatch):
    balances(monkeypatch, Deposits=(1500, 1500, 1500, 1500))
    for tag in ("AssetsCurrent", "LiabilitiesCurrent"):
        monkeypatch.delitem(test_ltm.BALANCES, tag)
    wb = workbook(restated_payload())
    assert "DCF" not in wb.sheetnames
    missing = row(wb["Valuation"], "Missing inputs (why a value is blank)")
    assert any("not the full year (P/S)" in str(text) for text in missing)
    labels = {text for sheet in ("Balance sheet", "Cash flow", "Ratios", "Valuation")
              for text in texts(wb[sheet])}
    assert not {"Net debt", "Free cash flow", "Current assets", "EV/EBITDA", "Net gearing"} & labels
    errors = [cell.coordinate for sheet in wb for cells in sheet.iter_rows() for cell in cells
              if isinstance(cell.value, str) and re.match(r"#(REF|NAME|VALUE|N/A)", cell.value)]
    assert not errors


def test_a_long_reason_fits_in_a_formula():
    assert max(map(len, re.findall('"([^"]*)"', reason("TRUE", "x" * 400)))) <= 255


def test_only_the_latest_blanks_are_printed(capsys):
    cli._print_missing({"2022": "no EPS", "2023": "no EPS", "latest": "no capex"})
    assert capsys.readouterr().out == (
        "blank in the latest valuation: no capex\n"
        "some earlier years have blanks too: see Missing inputs on the Valuation sheet\n")
    cli._print_missing({})
    assert not capsys.readouterr().out


@pytest.mark.parametrize("price, said", [("30", False), ("", True)])
def test_a_missing_key_matters_only_without_a_price(tmp_path, monkeypatch, capsys, price, said):
    def no_key():
        raise ConfigError("EODHD_API_KEY is not set")
    path = tmp_path / "T.csv"
    path.write_text(f"fiscal_year,price,currency,source,retrieved\nlatest,{price},USD,t,2024-12-01\n")
    monkeypatch.setattr(cli, "_eodhd", no_key)
    monkeypatch.setattr(cli, "_price_path", lambda company: path)
    step = cli.PriceStep(download=True)
    step.fill(None, None, "T")
    step.finish()
    assert ("EODHD_API_KEY" in capsys.readouterr().out) is said
