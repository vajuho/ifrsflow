from datetime import date

from ifrsflow.validate import check_balance_sheet, run_checks


def test_balanced():
    assert check_balance_sheet(100.0, 60.0, 40.0)


def test_small_rounding_error_ok():
    assert check_balance_sheet(1000.0, 600.0, 399.0)


def test_unbalanced_fails():
    assert not check_balance_sheet(100.0, 60.0, 20.0)


END = date(2024, 12, 31)


def _row(item, value, statement="balance", period_end=END, filing_period_end=END):
    return {"filing_id": "f1", "period_end": period_end, "filing_period_end": filing_period_end,
            "statement": statement, "item": item, "value": value}


def _status(results, name, period_end=END):
    return next((r["status"] for r in results
                 if r["check_name"] == name and r["period_end"] == period_end), None)


def test_run_checks_balance_and_gross_profit():
    rows = [_row("total_assets", 100), _row("total_liabilities", 60), _row("total_equity", 40),
            _row("revenue", 50, "income"), _row("cost_of_revenue", 30, "income"),
            _row("gross_profit", 25, "income")]
    res = run_checks(rows)
    assert _status(res, "balance_sheet") == "pass"
    assert _status(res, "gross_profit") == "fail"
    assert _status(res, "has_revenue") == "pass"
    assert _status(res, "has_total_assets") == "pass"


def test_balance_falls_back_to_liabilities_and_equity_total():
    rows = [_row("total_assets", 100), _row("total_liabilities_and_equity", 90)]
    assert _status(run_checks(rows), "balance_sheet") == "fail"
    rows = [_row("total_assets", 100), _row("total_liabilities_and_equity", 100)]
    assert _status(run_checks(rows), "balance_sheet") == "skip"


def test_temporary_equity_counts_toward_balance():
    # NVIDIA FY2016: 87m of convertible-note equity sat between liabilities and equity
    rows = [_row("total_assets", 7370), _row("total_liabilities", 2814),
            _row("total_equity", 4469), _row("temporary_equity", 87)]
    assert _status(run_checks(rows), "balance_sheet") == "pass"


def test_incomplete_comparative_period_is_not_flagged():
    prior = date(2022, 12, 31)
    rows = [_row("total_assets", 100), _row("total_liabilities", 60), _row("total_equity", 40),
            _row("revenue", 50, "income"),
            _row("total_equity", 30, period_end=prior)]  # opening equity only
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
