"""Resolve a ticker, LEI, ISIN or company name to a Company.

company_id does not depend on how the company was looked up: SEC filers get
``cik:<10 digits>``, everyone else ``lei:<LEI>``.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Protocol

import requests

from ifrsflow.files import write_file
from ifrsflow.http import HttpClient, default_client
from ifrsflow.models import Company, SourceDataError

DEFAULT_TICKER_FILE = Path("data/raw/edgar/company_tickers.json")
TICKER_URL = "https://www.sec.gov/files/company_tickers.json"
GLEIF_API = "https://api.gleif.org/api/v1/lei-records"
ESEF_API = "https://filings.xbrl.org/api"

LEI_RE = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
# Company forms and fillers left out when names are compared
_LEGAL_WORDS = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "llc",
    "plc", "sa", "se", "ag", "kgaa", "nv", "bv", "ab", "aktiebolag", "aktiebolaget", "abp",
    "asa", "as", "aktieselskab", "oyj", "oy", "spa", "sca", "sab", "publ", "the", "de",
    "class", "a", "b",  # not "holding" or "group": Novo Holdings is not Novo Nordisk
}
_DOTTED = re.compile(r"(?<=\b\w)[./](?=\w\b)")       # "A/S", "S.p.A." -> "AS", "SpA"
_SPACED = re.compile(r"\b(a) (s)\b|\b(s) (a)\b|\b(n) (v)\b")  # SEC writes "NOVO NORDISK A S"
_LETTERS = str.maketrans({"ø": "o", "æ": "ae", "ß": "ss", "ł": "l", "đ": "d"})


class CompanyNotFoundError(Exception):
    pass


class AmbiguousCompanyError(CompanyNotFoundError):
    def __init__(self, query: str, candidates: list[str]) -> None:
        self.candidates = candidates
        listed = "\n  ".join(candidates[:15])
        more = f"\n  and {len(candidates) - 15} more" if len(candidates) > 15 else ""
        super().__init__(f"{query!r} is not the exact name of one company. Did you mean one of "
                         f"these? Use its ticker or LEI:\n  {listed}{more}")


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
        flt = json.dumps([{"name": "name", "op": "ilike", "val": f"%{search_word(name)}%"}])
        data = self.http.get_json(f"{ESEF_API}/entities",
                                  params={"filter": flt, "page[size]": 50})
        return [{"lei": e["attributes"]["identifier"], "name": e["attributes"]["name"]}
                for e in data["data"]]


class NoDirectory:
    """Without network access only stored companies and SEC's ticker list can be used."""

    def lei_record(self, lei: str) -> dict | None:
        raise CompanyNotFoundError(f"{lei} is not stored yet; run without --offline")

    def leis_for_isin(self, isin: str) -> list[dict]:
        raise CompanyNotFoundError(f"{isin} is not stored yet; run without --offline")

    def search_esef_entities(self, name: str) -> list[dict]:
        return []


def download_ticker_file(path: Path = DEFAULT_TICKER_FILE,
                         http: HttpClient | None = None) -> Path:
    resp = (http or default_client()).get(TICKER_URL)
    resp.json()  # a broken download must not replace a good file
    write_file(path, resp.content)
    return Path(path)


def load_ticker_map(path: Path = DEFAULT_TICKER_FILE) -> dict[str, dict[str, str]]:
    try:
        raw = json.loads(Path(path).read_bytes())
    except ValueError:
        raise SourceDataError(f"{path} is damaged; run `ifrsflow update-tickers`") from None
    ticker_map: dict[str, dict[str, str]] = {}
    for entry in raw.values():
        ticker = entry["ticker"].upper()
        ticker_map.setdefault(
            ticker,
            {"cik": str(entry["cik_str"]).zfill(10), "name": entry["title"]},
        )
    return ticker_map


def _name_words(name: str) -> list[str]:
    """The words of a company name in lower case, without the company form."""
    text = _DOTTED.sub("", name.lower().replace("&", " and "))
    text = " ".join(re.sub(r"[^\w]|_", " ", text).split())
    words = _SPACED.sub(lambda m: "".join(filter(None, m.groups())), text).split()
    return [w for w in words if w not in _LEGAL_WORDS] or words


def search_word(name: str) -> str:
    """The longest word finds a name however its other parts are written."""
    return max(_name_words(name), key=len)


def normalize_name(name: str) -> str:
    """For comparing names: "Ørsted A/S" -> "orsted"."""
    text = " ".join(_name_words(name)).translate(_LETTERS)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().strip() or text


def _sec_company(ticker: str, match: dict, *, lei: str | None = None,
                 isin: str | None = None, country: str | None = None) -> Company:
    # SEC's list has foreign companies too, so the country is known only from GLEIF
    return Company(company_id=f"cik:{match['cik']}", name=match["name"], ticker=ticker,
                   country=country, cik=match["cik"], lei=lei, isin=isin)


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


def is_identifier(query: str) -> bool:
    return bool(LEI_RE.match(query.upper()) or ISIN_RE.match(query.upper()))


def resolve(query: str, ticker_map: dict, directory: Directory | None = None) -> Company:
    """Resolve, in order: SEC ticker, LEI, ISIN, then company name."""
    query = query.strip()
    key = query.upper()
    if not key:
        raise CompanyNotFoundError("the company name is empty")

    if key in ticker_map:
        return _sec_company(key, ticker_map[key])

    directory = directory or RemoteDirectory()
    if LEI_RE.match(key):
        rec, isin = directory.lei_record(key), None
        if rec is None:
            raise CompanyNotFoundError(f"No LEI record found for {query!r}")
    elif ISIN_RE.match(key):
        recs, isin = directory.leis_for_isin(key), key
        if not recs:
            raise CompanyNotFoundError(f"GLEIF does not know which company has the ISIN {key}; "
                                       "use the company's name or LEI")
        rec = recs[0]
    else:
        return _resolve_name(query, ticker_map, directory)

    us = _find_us_by_name(rec["name"], ticker_map) if rec["country"] == "US" else None
    if us:
        return _sec_company(*us, lei=rec["lei"], isin=isin, country="US")
    return _lei_company(rec["lei"], rec["name"], rec["country"], isin=isin)


def _resolve_name(query: str, ticker_map: dict, directory: Directory) -> Company:
    """The one company with exactly this name, apart from its company form. Names that only
    contain the query are suggested, never chosen: "KONE" is also in "Konecranes"."""
    target = normalize_name(query)
    exact: dict[str, Company] = {}
    similar: dict[str, Company] = {}

    def consider(company: Company) -> None:
        name = normalize_name(company.name)
        if name == target:
            exact.setdefault(company.company_id, company)
        elif f" {target} " in f" {name} ":
            similar.setdefault(company.company_id, company)

    for ticker, m in ticker_map.items():
        consider(_sec_company(ticker, m))
    for e in directory.search_esef_entities(query):
        consider(_lei_company(e["lei"], e["name"], None))

    if len(exact) != 1:
        found = exact or similar
        if not found:
            raise CompanyNotFoundError(f"No company found for {query!r}; check the spelling, or use "
                                       "its LEI")
        raise AmbiguousCompanyError(query, [
            f"{c.name}: {c.ticker} (US filings)" if c.cik else f"{c.name}: {c.lei} (European filings)"
            for c in found.values()])
    chosen = next(iter(exact.values()))
    if chosen.lei:  # the ESEF search does not return the country
        rec = directory.lei_record(chosen.lei)
        if rec:
            chosen = _lei_company(chosen.lei, chosen.name, rec["country"])
    return chosen
