from datetime import date

from conftest import edgar_fact

from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
from ifrsflow.storage import init_db, upsert_company, upsert_rows, upsert_validation
from ifrsflow.validate import run_checks


def test_schema_creates_tables(tmp_path):
    con = init_db(str(tmp_path / "t.duckdb"))
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert {"companies", "filings", "financials", "validation_results"} <= tables


def _loaded(edgar_payload, times=1):
    con = init_db(":memory:")
    rows = normalize_edgar(edgar_payload, "cik:1")
    for _ in range(times):
        upsert_company(con, Company(company_id="cik:1", name="Test Corp", cik="1"))
        upsert_rows(con, rows)
        upsert_validation(con, run_checks(rows))
    return con, rows


def test_upsert_is_idempotent(edgar_payload):
    con, rows = _loaded(edgar_payload, times=2)

    def count(table):
        return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    assert count("companies") == 1
    assert count("filings") == 2
    assert count("financials") == len(rows)
    assert count("validation_results") == len(run_checks(rows))


def test_upsert_updates_changed_values(edgar_payload):
    con, rows = _loaded(edgar_payload)
    changed = [dict(r, value=r["value"] * 2) for r in rows]
    upsert_rows(con, changed)
    total = con.execute("SELECT sum(value) FROM financials").fetchone()[0]
    assert total == sum(r["value"] for r in changed)


def test_company_upsert_keeps_known_fields(edgar_payload):
    con, _ = _loaded(edgar_payload)
    upsert_company(con, Company(company_id="cik:1", name="Test Corp",
                                accounting_standard="US-GAAP"))
    assert con.execute("SELECT cik, accounting_standard FROM companies").fetchone() == (
        "1", "US-GAAP")


def _revenue_2023(con, view):
    return con.execute(
        f"SELECT value FROM {view} WHERE item = 'revenue' AND period_end = DATE '2023-12-31'"
    ).fetchone()


def test_latest_view_uses_restated_value(edgar_payload):
    con, _ = _loaded(edgar_payload)
    assert _revenue_2023(con, "financials_latest") == (1050.0,)


def test_as_of_is_point_in_time(edgar_payload):
    con, _ = _loaded(edgar_payload)
    assert _revenue_2023(con, "financials_as_of(DATE '2024-06-30')") == (1000.0,)
    assert _revenue_2023(con, "financials_as_of(DATE '2025-06-30')") == (1050.0,)
    assert _revenue_2023(con, "financials_as_of(DATE '2024-01-01')") is None


def test_comparative_flag(edgar_payload):
    con, _ = _loaded(edgar_payload)
    flags = dict(con.execute(
        "SELECT filing_id, is_comparative FROM financials_versions "
        "WHERE item = 'revenue' AND period_end = DATE '2023-12-31'").fetchall())
    assert flags == {"edgar:1:0000000001-24-000001": False,
                     "edgar:1:0000000001-25-000001": True}
    assert con.execute("SELECT period_end FROM filings ORDER BY 1").fetchall() == [
        (date(2023, 12, 31),), (date(2024, 12, 31),)]


def test_rerun_drops_items_no_longer_produced(edgar_payload):
    con, rows = _loaded(edgar_payload)
    upsert_rows(con, [r for r in rows if r["item"] != "net_income"])
    assert con.execute(
        "SELECT count(*) FROM financials WHERE item = 'net_income'").fetchone() == (0,)


def test_refetch_drops_filings_no_longer_produced(edgar_payload):
    con, rows = _loaded(edgar_payload)
    kept = rows[0]["filing_id"]
    upsert_rows(con, [r for r in rows if r["filing_id"] == kept])
    filings = {r[0] for r in con.execute("SELECT filing_id FROM filings").fetchall()}
    checked = {r[0] for r in con.execute("SELECT filing_id FROM validation_results").fetchall()}
    assert filings == {kept}
    assert checked <= {kept}


def test_latest_cash_ignores_restricted_cash_from_later_filing():
    """Apple: the FY2020 10-K balance sheet shows cash of 38,016 at 2020-09-26; the
    FY2022 10-K shows that date only in its cash flow statement, as cash including
    restricted cash, 39,789. The balance-sheet figure must stay."""
    k20, k22 = "0000320193-20-000096", "0000320193-22-000108"
    ni = [edgar_fact(57411, "2020-09-26", k20, "2020-10-30", start="2019-09-29"),
          edgar_fact(57411, "2020-09-26", k22, "2022-10-28", start="2019-09-29"),
          edgar_fact(99803, "2022-09-24", k22, "2022-10-28", start="2021-09-26")]
    payload = {"cik": 320193, "entityName": "Apple Inc.", "facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": ni}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [
            edgar_fact(38016, "2020-09-26", k20, "2020-10-30"),
            edgar_fact(23646, "2022-09-24", k22, "2022-10-28")]}},
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": {"units": {"USD": [
            edgar_fact(39789, "2020-09-26", k22, "2022-10-28"),
            edgar_fact(24977, "2022-09-24", k22, "2022-10-28")]}},
    }}}
    con = init_db(":memory:")
    upsert_company(con, Company(company_id="cik:320193", name="Apple Inc.", cik="320193"))
    upsert_rows(con, normalize_edgar(payload, "cik:320193"))
    cash = dict(con.execute("SELECT period_end, value FROM financials_latest "
                            "WHERE item = 'cash'").fetchall())
    assert cash == {date(2020, 9, 26): 38016, date(2022, 9, 24): 23646}
    as_of = con.execute("SELECT value FROM financials_as_of(DATE '2023-01-01') "
                        "WHERE item = 'cash' AND period_end = DATE '2020-09-26'").fetchone()
    assert as_of == (38016,)


def test_two_companies_can_file_one_report_together(edgar_payload):
    con = init_db(":memory:")
    for cik in (1, 2):  # a parent and its subsidiary, with the same accession numbers
        company = Company(f"cik:{cik}", f"Test {cik}", cik=str(cik))
        upsert_company(con, company)
        upsert_rows(con, normalize_edgar({**edgar_payload, "cik": cik}, company.company_id))
    counts = con.execute("SELECT count(*) FROM financials_latest GROUP BY company_id").fetchall()
    assert len(counts) == 2 and counts[0] == counts[1]
