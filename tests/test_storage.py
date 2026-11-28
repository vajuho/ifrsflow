from ifrsflow.storage import init_db


def test_schema_creates_tables(tmp_path):
    con = init_db(str(tmp_path / "t.duckdb"))
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert {"companies", "filings", "financials"} <= tables
