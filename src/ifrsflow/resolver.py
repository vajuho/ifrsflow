"""Resolve a ticker, LEI, ISIN or company name to a Company.

company_id does not depend on how the company was looked up: SEC filers get
``cik:<10 digits>``, everyone else ``lei:<LEI>``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Protocol

import requests

from ifrsflow.http import HttpClient, default_client
from ifrsflow.models import Company

DEFAULT_TICKER_FILE = Path("data/raw/edgar/company_tickers.json")
TICKER_URL = "https://www.sec.gov/files/company_tickers.json"
GLEIF_API = "https://api.gleif.org/api/v1/lei-records"
ESEF_API = "https://filings.xbrl.org/api"

LEI_RE = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_LEGAL_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited",
    "plc", "sa", "se", "ag", "nv", "ab", "asa", "oyj", "abp", "spa", "the", "group",
    "holding", "holdings", "de", "class", "a", "b",
}


class CompanyNotFoundError(Exception):
    pass


class AmbiguousCompanyError(CompanyNotFoundError):
    def __init__(self, query: str, candidates: list[str]) -> None:
        self.candidates = candidates
        listed = "\n  ".join(candidates[:15])
        super().__init__(
            f"{query!r} matches {len(candidates)} companies; use a ticker or LEI:\n  {listed}"
        )


class Directory(Protocol):
    """Registries (GLEIF, filings.xbrl.org) used for non-ticker queries."""

    def lei_record(self, lei: str) -> dict | None: ...           # {lei, name, country}
    def leis_for_isin(self, isin: str) -> list[dict]: ...         # [{lei, name, country}]
    def search_esef_entities(self, name: str) -> list[dict]: ...  # [{lei, name}]


class RemoteDirectory:
    def __init__(self, http: HttpClient | None = None) -> None:
        self.http = http or default_client()

    @staticmethod
    def _gleif_record(rec: dict) -> dict:
        entity = rec["attributes"]["entity"]
        return {
            "lei": rec["id"],
            "name": entity["legalName"]["name"],
            "country": entity["legalAddress"].get("country"),
        }

    def lei_record(self, lei: str) -> dict | None:
        try:
            data = self.http.get_json(f"{GLEIF_API}/{lei}")
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return None
            raise
        return self._gleif_record(data["data"])

    def leis_for_isin(self, isin: str) -> list[dict]:
        data = self.http.get_json(GLEIF_API, params={"filter[isin]": isin})
        return [self._gleif_record(r) for r in data["data"]]

    def search_esef_entities(self, name: str) -> list[dict]:
        flt = json.dumps([{"name": "name", "op": "ilike", "val": f"%{name}%"}])
        data = self.http.get_json(f"{ESEF_API}/entities",
                                  params={"filter": flt, "page[size]": 50})
        return [{"lei": e["attributes"]["identifier"], "name": e["attributes"]["name"]}
                for e in data["data"]]


def download_ticker_file(path: Path = DEFAULT_TICKER_FILE,
                         http: HttpClient | None = None) -> Path:
    resp = (http or default_client()).get(TICKER_URL)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(resp.content)
    return path


def load_ticker_map(path: Path = DEFAULT_TICKER_FILE) -> dict[str, dict[str, str]]:
    raw = json.loads(Path(path).read_text())
    ticker_map: dict[str, dict[str, str]] = {}
    for entry in raw.values():
        ticker = entry["ticker"].upper()
        ticker_map.setdefault(
            ticker,
            {"cik": str(entry["cik_str"]).zfill(10), "name": entry["title"]},
        )
    return ticker_map


def normalize_name(name: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", name.lower().replace("&", " and ")).split()
    core = [w for w in words if w not in _LEGAL_SUFFIXES]
    return " ".join(core or words)


def _us_company(ticker: str, match: dict, *, lei: str | None = None,
                isin: str | None = None) -> Company:
    return Company(
        company_id=f"cik:{match['cik']}",
        name=match["name"],
        ticker=ticker,
        country="US",
        cik=match["cik"],
        lei=lei,
        isin=isin,
    )


def _lei_company(lei: str, name: str, country: str | None,
                 isin: str | None = None) -> Company:
    return Company(company_id=f"lei:{lei}", name=name, country=country, lei=lei, isin=isin)


def _find_us_by_name(name: str, ticker_map: dict) -> tuple[str, dict] | None:
    target = normalize_name(name)
    hits: dict[str, tuple[str, dict]] = {}
    for ticker, m in ticker_map.items():
        if normalize_name(m["name"]) == target:
            # SEC lists the primary share class first
            hits.setdefault(m["cik"], (ticker, m))
    return next(iter(hits.values())) if len(hits) == 1 else None


def resolve(query: str, ticker_map: dict | None = None,
            directory: Directory | None = None) -> Company:
    """Resolve, in order: SEC ticker, LEI, ISIN, then company name."""
    if ticker_map is None:
        ticker_map = load_ticker_map()
    query = query.strip()
    key = query.upper()

    if key in ticker_map:
        return _us_company(key, ticker_map[key])

    directory = directory or RemoteDirectory()
    if LEI_RE.match(key):
        rec = directory.lei_record(key)
        if rec is None:
            raise CompanyNotFoundError(f"No LEI record found for {query!r}")
        us = _find_us_by_name(rec["name"], ticker_map) if rec["country"] == "US" else None
        if us:
            return _us_company(us[0], us[1], lei=key)
        return _lei_company(key, rec["name"], rec["country"])

    if ISIN_RE.match(key):
        recs = directory.leis_for_isin(key)
        if not recs:
            raise CompanyNotFoundError(f"No LEI found for ISIN {query!r} (GLEIF has no mapping)")
        rec = recs[0]
        us = _find_us_by_name(rec["name"], ticker_map) if key.startswith("US") else None
        if us:
            return _us_company(us[0], us[1], lei=rec["lei"], isin=key)
        return _lei_company(rec["lei"], rec["name"], rec["country"], isin=key)

    return _resolve_name(query, ticker_map, directory)


def _resolve_name(query: str, ticker_map: dict, directory: Directory) -> Company:
    target = normalize_name(query)
    candidates: dict[str, tuple[bool, Company]] = {}  # company_id -> (exact match, company)

    for ticker, m in ticker_map.items():
        norm = normalize_name(m["name"])
        if norm == target or (len(target) >= 4 and target in norm):
            c = _us_company(ticker, m)
            candidates.setdefault(c.company_id, (norm == target, c))

    for e in directory.search_esef_entities(query):
        c = _lei_company(e["lei"], e["name"], None)
        candidates.setdefault(c.company_id, (normalize_name(e["name"]) == target, c))

    exact = [c for is_exact, c in candidates.values() if is_exact]
    if len(exact) == 1:
        chosen = exact[0]
    elif len(candidates) == 1:
        chosen = next(iter(candidates.values()))[1]
    elif not candidates:
        raise CompanyNotFoundError(f"No company found for {query!r}")
    else:
        pool = exact or [c for _, c in candidates.values()]
        raise AmbiguousCompanyError(
            query, [f"{c.name} ({c.ticker or c.lei})" for c in pool]
        )

    if chosen.country is None:  # ESEF entity search does not return the country
        rec = directory.lei_record(chosen.lei)
        if rec:
            chosen = _lei_company(chosen.lei, chosen.name, rec["country"])
    return chosen
