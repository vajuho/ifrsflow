"""resolve -> pick source -> fetch raw -> normalize -> store -> validate"""
from __future__ import annotations

import logging
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path

import duckdb

from ifrsflow.http import ConfigError
from ifrsflow.models import Company
from ifrsflow.normalize import detect_standard, normalize
from ifrsflow.progress import waiting
from ifrsflow.resolver import (
    DEFAULT_TICKER_FILE,
    AmbiguousCompanyError,
    CompanyNotFoundError,
    Directory,
    NoDirectory,
    download_ticker_file,
    is_identifier,
    load_ticker_map,
    normalize_name,
    resolve,
)
from ifrsflow.sources import pick_source
from ifrsflow.sources.base import Source
from ifrsflow.storage import upsert_company, upsert_rows, upsert_validation
from ifrsflow.validate import run_checks

log = logging.getLogger(__name__)


@dataclass
class IngestResult:
    company: Company
    source: str
    filings: int
    rows: int
    checks: Counter = field(default_factory=Counter)
    failures: list[dict] = field(default_factory=list)


def stored_company(con: duckdb.DuckDBPyConnection, query: str) -> Company | None:
    """The one company with stored figures that the query means: by ticker, LEI, ISIN, CIK
    or name."""
    companies = [Company(*row) for row in con.execute(
        "SELECT * FROM companies WHERE company_id IN (SELECT company_id FROM filings)").fetchall()]
    key = query.strip().upper()
    hits = [c for c in companies
            if key in (c.ticker, c.lei, c.isin, c.cik, c.company_id.upper())]
    if not hits:
        hits = [c for c in companies if normalize_name(c.name) == normalize_name(query)]
    return hits[0] if len(hits) == 1 else None


def find_company(query: str, offline: bool = False, ticker_path: Path = DEFAULT_TICKER_FILE,
                 directory: Directory | None = None) -> Company:
    """Look the company up. SEC's ticker list needs SEC_USER_AGENT; without it, only
    European companies can be found."""
    if offline:
        directory = NoDirectory()
    ticker_map: dict = {}
    problem = None
    if Path(ticker_path).exists():
        ticker_map = load_ticker_map(ticker_path)
    elif not offline:
        try:
            ticker_map = load_ticker_map(download_ticker_file(ticker_path))
        except ConfigError as exc:
            problem = exc
    try:
        with nullcontext() if offline else waiting(f"looking up {query}", keep=False):
            company = resolve(query, ticker_map, directory)
    except CompanyNotFoundError as exc:
        if offline:
            raise CompanyNotFoundError(f"{exc} (offline: only stored companies and SEC's "
                                       "ticker list were searched)") from None
        if problem and not isinstance(exc, AmbiguousCompanyError) and not is_identifier(query):
            raise CompanyNotFoundError(
                f"{query!r} was not found among European companies (check the spelling), and US "
                f"companies could not be searched: {problem}") from None
        raise
    if problem:
        log.warning("US companies were not searched: SEC_USER_AGENT is missing from .env")
    return company


def ingest(company: Company, con: duckdb.DuckDBPyConnection, *, offline: bool = False,
           sources: list[Source] | None = None) -> IngestResult:
    source = pick_source(company, sources)
    rows = normalize(source.fetch(company, offline=offline))
    if not rows:
        raise LookupError(f"{company.name} ({company.company_id}) has no annual-report figures "
                          f"in {source.name.upper()}")
    company = replace(company, accounting_standard=detect_standard(rows))

    upsert_company(con, company)
    upsert_rows(con, rows)
    results = run_checks(rows)
    upsert_validation(con, results)

    return IngestResult(
        company=company,
        source=source.name,
        filings=len({r["filing_id"] for r in rows}),
        rows=len(rows),
        checks=Counter(r["status"] for r in results),
        failures=[r for r in results if r["status"] == "fail"],
    )
