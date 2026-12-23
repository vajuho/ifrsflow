import json
from datetime import date

import pytest

from ifrsflow.models import RawFiling
from ifrsflow.normalize import (
    _oim_date,
    annual_rows,
    detect_standard,
    fiscal_year,
    is_annual_report,
    normalize,
    normalize_edgar,
    xbrl_json_facts,
)


def _by(rows, **kw):
    return [r for r in rows if all(r[k] == v for k, v in kw.items())]


def test_edgar_keeps_only_annual_values(edgar_payload):
    rows = normalize_edgar(edgar_payload, "cik:1")
    revenue = _by(rows, item="revenue")
    assert sorted(r["value"] for r in revenue) == [1000, 1050, 1200]
    assert all(r["form"] == "10-K" for r in rows)


def test_edgar_tag_priority(edgar_payload):
    rows = normalize_edgar(edgar_payload, "cik:1")
    [rev] = _by(rows, item="revenue", period_end=date(2024, 12, 31))
    assert rev["value"] == 1200
    assert rev["source_tag"] == "us-gaap:Revenues"


def test_edgar_restatement_kept_as_separate_versions(edgar_payload):
    rows = normalize_edgar(edgar_payload, "cik:1")
    versions = _by(rows, item="revenue", period_end=date(2023, 12, 31))
    assert {(r["filing_id"], r["value"], r["filed_date"]) for r in versions} == {
        ("edgar:0000000001-24-000001", 1000, date(2024, 2, 15)),
        ("edgar:0000000001-25-000001", 1050, date(2025, 2, 14)),
    }


def test_edgar_balance_only_at_year_ends(edgar_payload):
    rows = normalize_edgar(edgar_payload, "cik:1")
    assets = _by(rows, item="total_assets")
    assert {r["period_end"] for r in assets} == {date(2023, 12, 31), date(2024, 12, 31)}
    assert all(r["statement"] == "balance" for r in assets)


def test_one_tag_feeds_several_items(edgar_payload):
    rows = normalize_edgar(edgar_payload, "cik:1")
    period = date(2024, 12, 31)
    assert _by(rows, item="equity_parent", period_end=period)[0]["value"] == 2500
    # no NCI-inclusive tag reported, so total equity falls back to StockholdersEquity
    assert _by(rows, item="total_equity", period_end=period)[0]["value"] == 2500


def test_filing_period_end_and_fiscal_year(edgar_payload):
    rows = normalize_edgar(edgar_payload, "cik:1")
    r = _by(rows, filing_id="edgar:0000000001-25-000001")[0]
    assert r["filing_period_end"] == date(2024, 12, 31)
    assert fiscal_year(date(2025, 1, 3)) == 2024   # 53-week year
    assert fiscal_year(date(2025, 1, 31)) == 2025  # January fiscal year-end
    assert fiscal_year(date(2024, 9, 28)) == 2024


def test_oim_dates():
    assert _oim_date("2025-01-01T00:00:00", is_end=True) == date(2024, 12, 31)
    assert _oim_date("2024-01-01T00:00:00", is_end=False) == date(2024, 1, 1)
    assert _oim_date("2024-12-31", is_end=True) == date(2024, 12, 31)
    assert _oim_date("2024-12-31T24:00:00", is_end=True) == date(2024, 12, 31)


def test_xbrl_json(xbrl_json_payload):
    facts = xbrl_json_facts(xbrl_json_payload, "esef:X", date(2025, 3, 1))
    rows = annual_rows(facts, "lei:X", "esef")
    assert _by(rows, item="revenue", period_end=date(2024, 12, 31))[0]["value"] == 2000
    assert _by(rows, item="revenue", period_end=date(2023, 12, 31))[0]["value"] == 1800
    [ni] = _by(rows, item="net_income")
    assert ni["value"] == 150  # attributable to parent beats total profit
    [assets] = _by(rows, item="total_assets")
    assert assets["period_end"] == date(2024, 12, 31)
    assert assets["unit"] == "EUR"
    assert detect_standard(rows) == "IFRS"


def test_normalize_esef_from_raw_files(tmp_path, xbrl_json_payload):
    folder = tmp_path / "LEI"
    folder.mkdir()
    attrs = {"period_end": "2024-12-31", "fxo_id": "LEI-2024-12-31-ESEF-FI-0",
             "published": "2025-03-01 08:00:00", "json_url": "/x.json", "error_count": 0}
    (folder / "index.json").write_text(json.dumps({"filings": [{"attributes": attrs}]}))
    (folder / "LEI-2024-12-31-ESEF-FI-0.json").write_text(json.dumps(xbrl_json_payload))
    raw = RawFiling("lei:LEI", "esef", None, str(folder / "index.json"))
    rows = normalize(raw)
    assert rows and all(r["filed_date"] == date(2025, 3, 1) for r in rows)
    assert rows[0]["filing_id"] == "esef:LEI-2024-12-31-ESEF-FI-0"


def test_interim_report_is_not_annual(xbrl_json_payload):
    assert is_annual_report(xbrl_json_payload)
    h1 = {"facts": {"f1": {"value": "900.0", "dimensions": {
        "concept": "ifrs-full:Revenue", "entity": "scheme:LEI", "unit": "iso4217:EUR",
        "period": "2024-01-01T00:00:00/2024-07-01T00:00:00"}}}}
    assert not is_annual_report(h1)


@pytest.mark.parametrize("tag,is_debt", [
    ("NES:CurrentPortionOfNonCurrentBondsIssuedShortTermBorrowingsAndCurrentLeaseLiabilities",
     True),  # Neste 2024
    ("kone:SharesAndOtherNonCurrentAssets", False),
    ("kone:ChangeInDepositsAndLoanReceivablesNet", False),
    ("abc:LoansReceivable", False),
    ("abc:InterestExpenseOnBorrowings", False),
    ("ifrs-full:NoncurrentBorrowings", False),  # has its own item
    ("ifrs-full:NoncurrentPortionOfNoncurrentBondsIssued", False),
    ("ifrs-full:BondsIssued", True),  # SKF 2025: not split into current and non-current
    ("airbus:LongtermFinancingLiabilities", True),
    ("voltalia:LongtermFinancing", True),
    ("tele2:InterestBearingCurrentLiabilities", True),
    ("tele2:NonInterestBearingLiabilitiesNonCurrent", False),
    ("KONE:InterestBearingNetDebtAtEndOfPeriod", False),
    ("eric:RevaluationOfBorrowings", False),
    ("HypoV:OfWhichDebtSecuritiesAtFairValueOption", False),  # a bank's assets
])
def test_other_debt_tags(tag, is_debt):
    from ifrsflow.normalize import is_other_debt_tag
    assert is_other_debt_tag(tag) is is_debt
