from datetime import date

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
    assert flags == {"edgar:0000000001-24-000001": False,
                     "edgar:0000000001-25-000001": True}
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
