from __future__ import annotations

import json
import logging
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

import duckdb

from ifrsflow.http import ConfigError
from ifrsflow.ltm import LastTwelveMonths, last_twelve_months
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
from ifrsflow.sources.edgar import newer_report
from ifrsflow.storage import (
    note_update,
    replace_ltm,
    upsert_company,
    upsert_rows,
    upsert_validation,
)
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
    companies = [Company(*row) for row in con.execute(
        "SELECT * FROM companies WHERE company_id IN (SELECT company_id FROM filings)").fetchall()]
    key = query.strip().upper()
    hits = [c for c in companies
            if key in (c.ticker, c.lei, c.isin, c.cik, c.company_id.upper())]
    if not hits:
        hits = [c for c in companies if normalize_name(c.name) == normalize_name(query)]
    return hits[0] if len(hits) == 1 else None


# SEC's ticker list needs SEC_USER_AGENT. Without it only European companies are found.
def find_company(query: str, offline: bool = False, ticker_path: Path = DEFAULT_TICKER_FILE,
                 directory: Directory | None = None) -> Company:
    if offline:
        directory = NoDirectory()
    ticker_map: dict = {}
    notes: list[str] = []
    problem = None
    if Path(ticker_path).exists():
        ticker_map = load_ticker_map(ticker_path)
    elif not offline:
        try:
            with waiting("downloading SEC's list of companies", keep=False):
                ticker_map = load_ticker_map(download_ticker_file(ticker_path))
        except ConfigError as exc:
            problem = exc
    try:
        with nullcontext() if offline else waiting(f"looking up {query}", keep=False):
            company = resolve(query, ticker_map, directory, notes)
    except CompanyNotFoundError as exc:
        if offline:
            raise CompanyNotFoundError(f"{exc} (offline: only stored companies and SEC's "
                                       "ticker list were searched)") from None
        if problem and not isinstance(exc, AmbiguousCompanyError) and not is_identifier(query):
            raise CompanyNotFoundError(
                f"{query!r} was not found among European companies (check the spelling), and US "
                f"companies could not be searched: {problem}") from None
        raise
    for note in notes:
        log.warning(note)
    if problem:
        log.warning("US companies were not searched: SEC_USER_AGENT is missing from .env")
    return company


def ingest(company: Company, con: duckdb.DuckDBPyConnection, *, offline: bool = False,
           sources: list[Source] | None = None) -> IngestResult:
    source = pick_source(company, sources)
    raw = source.fetch(company, offline=offline)
    rows = normalize(raw)
    if not rows:
        raise LookupError(f"{company.name} ({company.company_id}) has no annual-report figures "
                          f"in {source.name.upper()}")
    company = replace(company, accounting_standard=detect_standard(rows))

    upsert_company(con, company)
    upsert_rows(con, rows)
    # only SEC has interim reports in a form that can be read; ESEF is annual reports
    ltm = LastTwelveMonths()
    if raw.source == "edgar":
        path = Path(raw.path)
        ltm = last_twelve_months(json.loads(path.read_bytes()), company.company_id)
        ltm.newer_report = newer_report(path)
    replace_ltm(con, company.company_id, ltm)
    if not offline:
        note_update(con, company.company_id, "reports", date.today())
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
