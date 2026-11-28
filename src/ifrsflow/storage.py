from __future__ import annotations

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    company_id VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    ticker VARCHAR,
    country VARCHAR,
    cik VARCHAR,
    lei VARCHAR,
    isin VARCHAR,
    accounting_standard VARCHAR
);

CREATE TABLE IF NOT EXISTS filings (
    filing_id VARCHAR PRIMARY KEY,
    company_id VARCHAR NOT NULL REFERENCES companies(company_id),
    source VARCHAR NOT NULL,
    fiscal_year INTEGER NOT NULL,
    period_end DATE NOT NULL,
    filed_date DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS financials (
    filing_id VARCHAR NOT NULL REFERENCES filings(filing_id),
    statement VARCHAR NOT NULL,     -- 'income' | 'balance' | 'cashflow'
    item VARCHAR NOT NULL,          -- canonical name, e.g. 'revenue'
    value DOUBLE NOT NULL,
    unit VARCHAR NOT NULL,          -- e.g. 'USD', 'EUR'
    PRIMARY KEY (filing_id, statement, item)
);
"""


def init_db(path: str = "data/processed/ifrsflow.duckdb") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(path)
    con.execute(SCHEMA)
    return con


def upsert_rows(con: duckdb.DuckDBPyConnection, rows: list[dict]) -> None:
    """TODO (you): insert rows idempotently (running twice must not duplicate).
    Hint: the primary keys above already define what 'same row' means;
    look at DuckDB's INSERT ... ON CONFLICT."""
    raise NotImplementedError
