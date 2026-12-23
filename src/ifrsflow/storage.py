"""DuckDB storage.

Every filing keeps its own version of each figure (including restated prior
years), so the data can be queried two ways:

* ``financials_latest``: the most recently filed value for each period. A value
  tagged with a substitute (``normalize.SUBSTITUTE_TAGS``) counts only when no filing
  reports that period with a proper tag.
* ``financials_as_of(DATE '2020-06-30')``: only what had been filed by that date
  (point-in-time, no look-ahead bias).
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import duckdb

from ifrsflow.models import Company
from ifrsflow.normalize import SUBSTITUTE_TAGS, fiscal_year

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    company_id VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    ticker VARCHAR,
    country VARCHAR,
    cik VARCHAR,
    lei VARCHAR,
    isin VARCHAR,
    accounting_standard VARCHAR     -- 'US-GAAP' | 'IFRS'
);

CREATE TABLE IF NOT EXISTS filings (
    filing_id VARCHAR PRIMARY KEY,  -- 'edgar:<cik>:<accession>' | 'esef:<fxo_id>'
    company_id VARCHAR NOT NULL REFERENCES companies(company_id),
    source VARCHAR NOT NULL,
    form VARCHAR,
    fiscal_year INTEGER NOT NULL,   -- of the filing's own reporting period
    period_end DATE NOT NULL,
    filed_date DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS financials (
    filing_id VARCHAR NOT NULL REFERENCES filings(filing_id),
    period_end DATE NOT NULL,       -- a filing also reports prior-year comparatives
    fiscal_year INTEGER NOT NULL,
    statement VARCHAR NOT NULL,     -- 'income' | 'balance' | 'cashflow' | 'pershare' | 'cover'
    item VARCHAR NOT NULL,          -- canonical name, e.g. 'revenue'
    value DOUBLE NOT NULL,
    unit VARCHAR NOT NULL,          -- e.g. 'USD', 'EUR'
    source_tag VARCHAR NOT NULL,    -- taxonomy tag the value came from
    PRIMARY KEY (filing_id, period_end, item)
);

CREATE TABLE IF NOT EXISTS validation_results (
    filing_id VARCHAR NOT NULL REFERENCES filings(filing_id),
    period_end DATE NOT NULL,
    check_name VARCHAR NOT NULL,
    status VARCHAR NOT NULL,        -- 'pass' | 'fail' | 'skip'
    detail VARCHAR,
    PRIMARY KEY (filing_id, period_end, check_name)
);

CREATE OR REPLACE VIEW financials_versions AS
SELECT fl.company_id, f.fiscal_year, f.period_end, f.statement, f.item, f.value,
       f.unit, f.source_tag, f.filing_id, fl.form, fl.filed_date,
       f.period_end <> fl.period_end AS is_comparative
FROM financials f JOIN filings fl USING (filing_id);

CREATE OR REPLACE VIEW financials_latest AS
SELECT * EXCLUDE (rn) FROM (
    SELECT *, row_number() OVER (
        PARTITION BY company_id, period_end, item
        ORDER BY (item, source_tag) IN ({substitutes}), filed_date DESC, filing_id DESC) AS rn
    FROM financials_versions
) WHERE rn = 1;

CREATE OR REPLACE MACRO financials_as_of(as_of) AS TABLE
SELECT * EXCLUDE (rn) FROM (
    SELECT *, row_number() OVER (
        PARTITION BY company_id, period_end, item
        ORDER BY (item, source_tag) IN ({substitutes}), filed_date DESC, filing_id DESC) AS rn
    FROM financials_versions
    WHERE filed_date <= as_of
) WHERE rn = 1;
""".format(substitutes=", ".join(f"('{item}', '{tag}')" for item, tag in SUBSTITUTE_TAGS))

DEFAULT_DB = "data/processed/ifrsflow.duckdb"


def init_db(path: str = DEFAULT_DB) -> duckdb.DuckDBPyConnection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(path)
    con.execute(SCHEMA)
    return con


def upsert_company(con: duckdb.DuckDBPyConnection, company: Company) -> None:
    row = asdict(company)
    cols = list(row)
    updates = ", ".join(f"{c} = COALESCE(excluded.{c}, companies.{c})"
                        for c in cols if c not in ("company_id", "country"))
    # earlier versions stored every SEC filer as a US company
    updates += (", country = CASE WHEN excluded.cik IS NULL "
                "THEN COALESCE(excluded.country, companies.country) ELSE excluded.country END")
    con.execute(
        f"INSERT INTO companies ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
        f"ON CONFLICT (company_id) DO UPDATE SET {updates}",
        [row[c] for c in cols],
    )


def upsert_rows(con: duckdb.DuckDBPyConnection, rows: list[dict]) -> None:
    """Store normalized rows, replacing the figures previously stored for the
    same companies, so re-running never duplicates and items or filings that a
    re-normalization no longer produces do not linger."""
    if not rows:
        return
    filings = {
        r["filing_id"]: (
            r["filing_id"], r["company_id"], r["source"], r["form"],
            fiscal_year(r["filing_period_end"]), r["filing_period_end"], r["filed_date"],
        )
        for r in rows
    }
    companies = {r["company_id"] for r in rows}
    _drop_stale_filings(con, companies, list(filings))
    con.execute("BEGIN")
    try:
        con.executemany(
            "DELETE FROM financials WHERE filing_id IN "
            "(SELECT filing_id FROM filings WHERE company_id = ?)",
            [(c,) for c in companies],
        )
        con.executemany(
            "INSERT INTO filings VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (filing_id) DO UPDATE SET form = excluded.form, "
            "fiscal_year = excluded.fiscal_year, period_end = excluded.period_end, "
            "filed_date = excluded.filed_date",
            list(filings.values()),
        )
        con.executemany(
            "INSERT INTO financials VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(r["filing_id"], r["period_end"], r["fiscal_year"], r["statement"],
              r["item"], r["value"], r["unit"], r["source_tag"]) for r in rows],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def _drop_stale_filings(con: duckdb.DuckDBPyConnection, companies: set[str],
                        keep: list[str]) -> None:
    """Delete the companies' filings that are not in ``keep``, with their figures
    and checks. Each statement commits on its own: DuckDB refuses to delete a
    referenced row in the transaction that deleted the rows referencing it."""
    stale = [(c, keep) for c in companies]
    where = "SELECT filing_id FROM filings WHERE company_id = ? AND NOT list_contains(?, filing_id)"
    con.executemany(f"DELETE FROM financials WHERE filing_id IN ({where})", stale)
    con.executemany(f"DELETE FROM validation_results WHERE filing_id IN ({where})", stale)
    con.executemany(
        "DELETE FROM filings WHERE company_id = ? AND NOT list_contains(?, filing_id)", stale)


def upsert_validation(con: duckdb.DuckDBPyConnection, results: list[dict]) -> None:
    if not results:
        return
    con.executemany("DELETE FROM validation_results WHERE filing_id = ?",
                    [(f,) for f in {r["filing_id"] for r in results}])
    con.executemany(
        "INSERT INTO validation_results VALUES (?, ?, ?, ?, ?)",
        [(r["filing_id"], r["period_end"], r["check_name"], r["status"], r["detail"])
         for r in results],
    )

