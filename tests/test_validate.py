from __future__ import annotations

from datetime import date

from ifrsflow.validate import implausible_dividend, run_checks

END = date(2024, 12, 31)


def make_row(item, value, statement="balance", period_end=END, filing_period_end=END):
    return {"filing_id": "f1", "period_end": period_end, "filing_period_end": filing_period_end,
            "statement": statement, "item": item, "value": value}


def status_of(results, name, period_end=END):
    return next((r["status"] for r in results
                 if r["check_name"] == name and r["period_end"] == period_end), None)


def test_run_checks_balance_and_gross_profit():
    rows = [make_row("total_assets", 100), make_row("total_liabilities", 60), make_row("total_equity", 40),
            make_row("revenue", 50, "income"), make_row("cost_of_revenue", 30, "income"),
            make_row("gross_profit", 25, "income")]
    res = run_checks(rows)
    assert status_of(res, "balance_sheet") == "pass"
    assert status_of(res, "gross_profit") == "fail"
    assert status_of(res, "has_revenue") == "pass"
    assert status_of(res, "has_total_assets") == "pass"


def test_balance_falls_back_to_liabilities_and_equity_total():
    rows = [make_row("total_assets", 100), make_row("total_liabilities_and_equity", 90)]
    assert status_of(run_checks(rows), "balance_sheet") == "fail"
    rows = [make_row("total_assets", 100), make_row("total_liabilities_and_equity", 100)]
    assert status_of(run_checks(rows), "balance_sheet") == "skip"


def test_temporary_equity_counts_toward_balance():
    # NVIDIA FY2016: 87m of convertible-note equity sat between liabilities and equity
    rows = [make_row("total_assets", 7370), make_row("total_liabilities", 2814),
            make_row("total_equity", 4469), make_row("temporary_equity", 87)]
    assert status_of(run_checks(rows), "balance_sheet") == "pass"


def test_incomplete_comparative_period_is_not_flagged():
    prior = date(2022, 12, 31)
    rows = [make_row("total_assets", 100), make_row("total_liabilities", 60), make_row("total_equity", 40),
            make_row("revenue", 50, "income"),
            make_row("total_equity", 30, period_end=prior)]  # opening equity only
    res = run_checks(rows)
    assert [r for r in res if r["period_end"] == prior] == []


def test_scale_check_flags_units_error():
    rows = []
    for year, assets in [(2021, 240e9), (2022, 242836.0), (2023, 250e9)]:
        end = date(year, 12, 31)
        rows.append({"filing_id": f"f{year}", "period_end": end, "filing_period_end": end,
                     "statement": "balance", "item": "total_assets", "value": assets})
    res = {r["filing_id"]: r["status"] for r in run_checks(rows) if r["check_name"] == "scale"}
    assert res == {"f2021": "pass", "f2022": "fail", "f2023": "pass"}


def test_dividend_in_the_wrong_unit():
    # Inditex tags its dividend of EUR 1.75 per share as 1,750,000 (EPS about 2)
    rows = [make_row("dividends_per_share", 1_750_000, "pershare"), make_row("eps_diluted", 1.99, "pershare")]
    assert status_of(run_checks(rows), "dividend_scale") == "fail"
    assert not implausible_dividend(1.75, 1.99)
    assert not implausible_dividend(12.0, 0.05)  # a special dividend after a poor year


def test_negative_capex_is_flagged():
    assert status_of(run_checks([make_row("capex", -306, "cashflow")]), "capex_sign") == "fail"
