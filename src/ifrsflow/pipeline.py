"""resolve -> pick source -> fetch raw -> normalize -> store -> validate"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

import duckdb

from ifrsflow.models import Company
from ifrsflow.normalize import detect_standard, normalize
from ifrsflow.resolver import (
    DEFAULT_TICKER_FILE,
    Directory,
    download_ticker_file,
    load_ticker_map,
    resolve,
)
from ifrsflow.sources import pick_source
from ifrsflow.sources.base import Source
from ifrsflow.storage import upsert_company, upsert_rows, upsert_validation
from ifrsflow.validate import run_checks


@dataclass
class IngestResult:
    company: Company
    source: str
    filings: int
    rows: int
    checks: Counter = field(default_factory=Counter)
    failures: list[dict] = field(default_factory=list)


def ensure_ticker_map(path: Path = DEFAULT_TICKER_FILE, offline: bool = False) -> dict:
    if not Path(path).exists():
        if offline:
            raise FileNotFoundError(f"{path} missing; run `ifrsflow update-tickers`")
        download_ticker_file(path)
    return load_ticker_map(path)


def ingest(query: str, con: duckdb.DuckDBPyConnection, *, offline: bool = False,
           ticker_map: dict | None = None, directory: Directory | None = None,
           sources: list[Source] | None = None) -> IngestResult:
    if ticker_map is None:
        ticker_map = ensure_ticker_map(offline=offline)
    company = resolve(query, ticker_map, directory)
    source = pick_source(company, sources)
    raw = source.fetch(company, offline=offline)
    rows = normalize(raw)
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
