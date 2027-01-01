from __future__ import annotations

import difflib
import json
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Protocol

import requests

from ifrsflow.files import write_file
from ifrsflow.http import ConfigError, HttpClient, default_client, is_not_found
from ifrsflow.models import Company, SourceDataError

DEFAULT_TICKER_FILE = Path("data/raw/edgar/company_tickers.json")
TICKER_URL = "https://www.sec.gov/files/company_tickers.json"
FUND_URL = "https://www.sec.gov/files/company_tickers_mf.json"
SEC_ASSETS = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/{taxonomy}/Assets.json"
GLEIF_API = "https://api.gleif.org/api/v1/lei-records"
GLEIF_FUZZY = "https://api.gleif.org/api/v1/fuzzycompletions"
ESEF_API = "https://filings.xbrl.org/api"

REGISTER = "look it up on the company's investor pages or at https://search.gleif.org"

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
FUND_SYMBOL = re.compile(r"[A-Z]{3,5}")
BRIEF = (5.0, 15.0)  # seconds to connect and to answer, when the site can be done without
MAX_CHECKED = 8  # companies whose reports are looked up before they are suggested
MAX_PARENTS = 5  # subsidiaries whose parent company is looked up
_LETTERS = str.maketrans({"ø": "o", "æ": "ae", "ß": "ss", "ł": "l", "đ": "d"})


class CompanyNotFoundError(Exception):
    pass


class AmbiguousCompanyError(CompanyNotFoundError):
    def __init__(self, query: str, candidates: list[str], hint: str = "") -> None:
        self.candidates = candidates
        listed = "\n  ".join(candidates[:15])
        more = f"\n  and {len(candidates) - 15} more" if len(candidates) > 15 else ""
        super().__init__(f"{query!r} does not point to exactly one company. Did you mean one of "
                         f"these? Use the ticker or LEI after its name:\n  {listed}{more}{hint}")


class Directory(Protocol):
    # Records from the register of LEIs: {lei, name, country, listed}
    def lei_record(self, lei: str) -> dict | None: ...
    def leis_for_isin(self, isin: str) -> list[dict]: ...
    def records_named(self, name: str) -> list[dict]: ...
    def records_spelled_like(self, name: str) -> list[dict]: ...

    # Companies at filings.xbrl.org: {lei, name}. A brief search does not wait long for a slow site.
    def search_esef_entities(self, name: str, brief: bool = False) -> list[dict]: ...
    def esef_entities(self, leis: list[str]) -> list[dict]: ...

    def with_figures(self, companies: list[Company]) -> list[Company]: ...
    def is_fund(self, symbol: str) -> bool: ...


class RemoteDirectory:
    def __init__(self, http: HttpClient | None = None) -> None:
        self.http = http or default_client()
        self._in_edgar: dict[str, bool] = {}

    @staticmethod
    def _gleif_record(rec: dict) -> dict:
        entity = rec["attributes"]["entity"]
        has_isin = "related" in rec.get("relationships", {}).get("isins", {}).get("links", {})
        return {
            "lei": rec["id"],
            "name": entity["legalName"]["name"],
            "country": entity["legalAddress"].get("country"),
            # investment funds have ISINs too: a German one is called UPM
            "listed": has_isin and entity.get("category") != "FUND",
        }

    def lei_record(self, lei: str) -> dict | None:
        data = self._get_or_none(f"{GLEIF_API}/{lei}")
        return self._gleif_record(data["data"]) if data else None

    def leis_for_isin(self, isin: str) -> list[dict]:
        data = self.http.get_json(GLEIF_API, params={"filter[isin]": isin})
        return [self._gleif_record(r) for r in data["data"]]

    def search_esef_entities(self, name: str, brief: bool = False) -> list[dict]:
        limits = {"retries": 0, "timeout": BRIEF} if brief else {}
        return self._entities("name", "ilike", search_pattern(name), **limits)

    def esef_entities(self, leis: list[str]) -> list[dict]:
        return self._entities("identifier", "in_", leis) if leis else []

    def _entities(self, field: str, op: str, value: str | list[str], **limits) -> list[dict]:
        condition = json.dumps([{"name": field, "op": op, "val": value}])
        data = self.http.get_json(f"{ESEF_API}/entities",
                                  params={"filter": condition, "page[size]": 1000}, **limits)
        return [{"lei": e["attributes"]["identifier"], "name": e["attributes"]["name"]}
                for e in data["data"] if e["attributes"]["name"]]

    # Companies that have or had this in their name, and the parents of subsidiaries: Nokian Tyres
    # is the name of subsidiaries of Nokian Renkaat
    def records_named(self, name: str) -> list[dict]:
        data = self.http.get_json(GLEIF_API, params={"filter[entity.names]": name,
                                                     "page[size]": 200})["data"]
        target = f" {normalize_name(name)} "
        names = {r["id"]: [f" {normalize_name(n)} " for n in self._all_names(r)] for r in data}
        found = [r for r in data if any(target in n for n in names[r["id"]])]
        found.sort(key=lambda r: not any(n.startswith(target) for n in names[r["id"]]))
        return self._with_parents(found)

    def records_spelled_like(self, name: str) -> list[dict]:
        similar = self.http.get_json(GLEIF_FUZZY, params={"field": "entity.legalName",
                                                          "q": name})["data"]
        leis = [s["relationships"]["lei-records"]["data"]["id"] for s in similar
                if "relationships" in s]
        if not leis:
            return []
        return self._with_parents(self.http.get_json(
            GLEIF_API, params={"filter[lei]": ",".join(leis)})["data"])

    def _with_parents(self, records: list[dict]) -> list[dict]:
        parents = [r["relationships"].get("ultimate-parent", {}).get("links", {}).get("lei-record")
                   for r in records]
        records = records + [self.http.get_json(url)["data"]
                             for url in [p for p in parents if p][:MAX_PARENTS]]
        return list({r["id"]: self._gleif_record(r) for r in records}.values())

    @staticmethod
    def _all_names(rec: dict) -> list[str]:
        entity = rec["attributes"]["entity"]
        others = entity.get("otherNames", []) + entity.get("transliteratedOtherNames", [])
        return [n["name"] for n in [entity["legalName"], *others]]

    # Sampo and H&M have a US ticker but report only in Europe, and filings.xbrl.org lists SAP
    # without any report
    def with_figures(self, companies: list[Company]) -> list[Company]:
        leis = [c.lei for c in companies if not c.cik]
        reporting = set()
        if leis:
            of_these = {"name": "entity", "op": "has",
                        "val": {"name": "identifier", "op": "in_", "val": leis}}
            data = self.http.get_json(f"{ESEF_API}/filings", params={
                "filter": json.dumps([of_these]), "page[size]": 1000})
            reporting = {f["attributes"]["fxo_id"][:20] for f in data["data"]}  # starts with the LEI
        return [c for c in companies
                if (self._has_sec_figures(c.cik) if c.cik else c.lei in reporting)]

    def _has_sec_figures(self, cik: str) -> bool:
        if cik not in self._in_edgar:
            try:
                self._in_edgar[cik] = any(
                    self._get_or_none(SEC_ASSETS.format(cik=cik, taxonomy=t))
                    for t in ("us-gaap", "ifrs-full"))
            except ConfigError:  # SEC cannot be asked without contact details
                return True
        return self._in_edgar[cik]

    # Mutual funds and exchange-traded funds
    def is_fund(self, symbol: str) -> bool:
        try:
            data = self.http.get_json(FUND_URL)
        except (ConfigError, requests.RequestException):
            return False
        place = data["fields"].index("symbol")
        return any(row[place] == symbol for row in data["data"])

    def _get_or_none(self, url: str) -> dict | None:
        try:
            return self.http.get_json(url)
        except requests.HTTPError as exc:
            if not is_not_found(exc):
                raise
            return None


# For --offline: only stored companies and SEC's ticker list can be used
class NoDirectory:
    def lei_record(self, lei: str) -> dict | None:
        raise CompanyNotFoundError(f"{lei} is not stored yet; run without --offline")

    def leis_for_isin(self, isin: str) -> list[dict]:
        raise CompanyNotFoundError(f"{isin} is not stored yet; run without --offline")

    def search_esef_entities(self, name: str, brief: bool = False) -> list[dict]:
        return []

    def esef_entities(self, leis: list[str]) -> list[dict]:
        return []

    def records_named(self, name: str) -> list[dict]:
        return []

    def records_spelled_like(self, name: str) -> list[dict]:
        return []

    def with_figures(self, companies: list[Company]) -> list[Company]:
        return companies

    def is_fund(self, symbol: str) -> bool:
        return False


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
            ticker, {"cik": str(entry["cik_str"]).zfill(10), "name": entry["title"]})
    return ticker_map


# The words of a name in lower case, without the company form
def _name_words(name: str) -> list[str]:
    text = re.sub("['’`´]", "", name.lower()).replace("&", " and ")  # McDonald's, H&M
    text = _DOTTED.sub("", text)
    text = " ".join(re.sub(r"[^\w]|_", " ", text).split())
    words = _SPACED.sub(lambda m: "".join(filter(None, m.groups())), text).split()
    return [w for w in words if w not in _LEGAL_WORDS] or words


# The longest word finds a name however its other parts are written. Vowels match any letter,
# because Wärtsilä is also typed Wartsila, except in short words, which would match too much.
def search_pattern(name: str) -> str:
    words = [w for w in _name_words(name) if w != "and"] or ["and"]
    word = max(words, key=len)
    if len(word) < 3:  # "H & M": the start of the name
        return "%".join(words) + "%"
    if len(word) > 4:
        word = re.sub("[aeiou]", "_", word.replace("ae", "%"))
    return f"%{word}%"


# For comparing names: Ørsted A/S -> orsted
@cache  # the 10,000 names of the ticker list are compared many times
def normalize_name(name: str) -> str:
    text = " ".join(_name_words(name)).translate(_LETTERS)
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().strip()
    # a Greek or Ukrainian name would lose nearly all of its letters
    return ascii_text if len(ascii_text) > len(text) / 2 else text


def _sec_company(ticker: str, match: dict, *, lei: str | None = None,
                 isin: str | None = None, country: str | None = None) -> Company:
    # SEC's list has foreign companies too, so the country is known only from GLEIF
    return Company(company_id=f"cik:{match['cik']}", name=match["name"], ticker=ticker,
                   country=country, cik=match["cik"], lei=lei, isin=isin)


def _lei_company(lei: str, name: str, country: str | None, isin: str | None = None) -> Company:
    return Company(company_id=f"lei:{lei}", name=name, country=country, lei=lei, isin=isin)


def _find_us_by_name(name: str, ticker_map: dict) -> tuple[str, dict] | None:
    target = normalize_name(name)
    hits: dict[str, tuple[str, dict]] = {}
    for ticker, match in ticker_map.items():
        if normalize_name(match["name"]) == target:
            hits.setdefault(match["cik"], (ticker, match))  # SEC lists the main share class first
    return next(iter(hits.values())) if len(hits) == 1 else None


def is_identifier(query: str) -> bool:
    return bool(LEI_RE.match(query.upper()) or ISIN_RE.match(query.upper()))


# Tries an SEC ticker, an LEI, an ISIN and then the name. `notes` gets what the user should know
# about the choice.
def resolve(query: str, ticker_map: dict, directory: Directory | None = None,
            notes: list[str] | None = None) -> Company:
    notes = [] if notes is None else notes
    query = query.strip()
    key = query.upper()
    if not key:
        raise CompanyNotFoundError("the company name is empty")

    ticker = key if key in ticker_map else re.sub("[./ ]", "-", key)  # SEC writes BRK-B
    if ticker in ticker_map:
        company = _sec_company(ticker, ticker_map[ticker])
        if key.isalpha() and key.lower() not in normalize_name(company.name).split():
            # SEB is a US ticker and a Swedish bank
            notes.append(f"{ticker} is the US ticker of {company.name}. If you meant another "
                         "company, use its full name or LEI")
        return company

    directory = directory or RemoteDirectory()
    if LEI_RE.match(key):
        record, isin = directory.lei_record(key), None
        if record is None:
            raise CompanyNotFoundError(f"No LEI record found for {query!r}; {REGISTER}")
    elif ISIN_RE.match(key):
        records, isin = directory.leis_for_isin(key), key
        if not records:
            raise CompanyNotFoundError(f"GLEIF does not know which company has the ISIN {key}; "
                                       "use the company's name or LEI")
        record = records[0]
    else:
        return _resolve_name(query, ticker_map, directory, notes)

    us = _find_us_by_name(record["name"], ticker_map) if record["country"] == "US" else None
    if us:
        return _sec_company(*us, lei=record["lei"], isin=isin, country="US")
    return _lei_company(record["lei"], record["name"], record["country"], isin=isin)


# Names that only contain the query are suggested, never chosen: Volvo is also in Volvo Car
def _resolve_name(query: str, ticker_map: dict, directory: Directory,
                  notes: list[str]) -> Company:
    target = normalize_name(query)
    exact: dict[str, Company] = {}
    similar: dict[str, Company] = {}

    def consider(company: Company) -> None:
        name = normalize_name(company.name)
        if name == target:
            exact.setdefault(company.company_id, company)
        elif f" {target} " in f" {name} " or _together(target.split()) in _starts(name, target):
            similar.setdefault(company.company_id, company)

    for ticker, match in ticker_map.items():
        consider(_sec_company(ticker, match))
    # Sampo and H&M have a US ticker but no figures there
    us = _with_figures(list((exact or similar).values()), directory)
    symbol = query.upper()
    fund = bool(not us and FUND_SYMBOL.fullmatch(symbol) and directory.is_fund(symbol))

    # The register of LEIs answers at once and filings.xbrl.org can take minutes. That is worth
    # waiting for only if the register has the name but does not lead to a listed company; it
    # does not know that Nokian Renkaat is one.
    records: list[dict] | None = None
    if not fund:
        try:
            records = directory.records_named(query)
        except requests.RequestException:
            pass
    listed = _listed_abroad(records or [])
    brief = bool(us or fund or listed or records == []
                 or _with_figures(_us_companies(records or [], ticker_map), directory))

    no_europe = ""  # why European companies could not be searched
    try:
        for e in directory.search_esef_entities(query, brief=brief):
            consider(_lei_company(e["lei"], e["name"], None))
    except requests.RequestException as exc:
        if not ticker_map and not listed:
            raise
        no_europe = f"European companies could not be searched: {exc}"
        for company in listed:  # as likely as a US company with the same name: Orion
            consider(company)

    # a single European one is taken as it is: the site can be slow, and fetching will tell
    found = list(exact.values())
    if len(found) > 1 or (found and found[0].cik):
        found = _with_figures(found, directory, europe=not no_europe)
    if len(found) == 1:
        others = [_describe(c) for c in list(similar.values())[:MAX_CHECKED]]
        lines = [no_europe] if no_europe else []
        if others:
            lines += ["Others with that name in theirs:", *others]
        if lines:
            notes.append("\n  ".join([f"{query!r} was read as {_describe(found[0])}", *lines]))
        return _with_country(found[0], directory)

    hint = f"\n{no_europe}" if no_europe else ""
    if no_europe and listed:
        hint += (". Until then, the European ones here are from the register of LEIs and may "
                 "have no reports")
    if {bool(c.cik) for c in found} == {True, False}:
        hint += ("\nIf these are the same company, the newest annual report is usually in both; "
                 "the US filings often go further back")
    if not found and not fund:
        found = (_with_figures(list(similar.values()), directory, europe=not no_europe)
                 or _related(query, records, ticker_map, directory, europe=not no_europe))
    if found:
        raise AmbiguousCompanyError(query, [_describe(c) for c in found], hint)
    raise CompanyNotFoundError(_why_not_found(query, fund, no_europe, list(exact.values())))


# The ESEF search does not return the country
def _with_country(company: Company, directory: Directory) -> Company:
    record = directory.lei_record(company.lei) if company.lei else None
    return _lei_company(company.lei, company.name, record["country"]) if record else company


def _why_not_found(query: str, fund: bool, no_europe: str, without_reports: list[Company]) -> str:
    if fund:
        return (f"{query.upper()} is a fund (a mutual fund or ETF). Funds have no company reports, "
                "so only companies can be used")
    if no_europe:
        return f"no US company with reports was found for {query!r}. {no_europe}"
    if without_reports:  # E.ON
        return (f"{without_reports[0].name} has no reports in SEC EDGAR or filings.xbrl.org, so it "
                "is not available")
    return (f"No company found for {query!r}. Check the spelling, or use the registered name, LEI "
            f"or ISIN; {REGISTER}. Some European companies are not available")


# Not checked if there are many companies, or if the site does not answer
def _with_figures(companies: list[Company], directory: Directory,
                  europe: bool = True) -> list[Company]:
    if len(companies) > MAX_CHECKED:
        return companies
    unchecked = [] if europe else [c for c in companies if not c.cik]
    try:
        return directory.with_figures([c for c in companies if c not in unchecked]) + unchecked
    except requests.RequestException:
        return companies


def _together(words: list[str]) -> str:
    return "".join(w for w in words if w != "and")


# The first words of a name written together, as people write Exxon Mobil and SEC ExxonMobil
# Holdings
def _starts(name: str, target: str) -> list[str]:
    words = name.split()
    return [_together(words[:n]) for n in range(1, len(target.split()) + 2)]


def _listed_abroad(records: list[dict]) -> list[Company]:
    return [_lei_company(r["lei"], r["name"], r["country"]) for r in records
            if r["listed"] and r["country"] != "US"]


def _us_companies(records: list[dict], ticker_map: dict) -> list[Company]:
    return [_sec_company(*us) for r in records if (us := _find_us_by_name(r["name"], ticker_map))]


# Companies known by another name (Google, HKScan), and names spelled almost like this
def _related(query: str, records: list[dict] | None, ticker_map: dict, directory: Directory,
             europe: bool) -> list[Company]:
    try:
        if records is None:
            records = directory.records_named(query)
        records = records or directory.records_spelled_like(query)
    except requests.RequestException:
        records = []  # only means fewer suggestions
    found = _us_companies(records, ticker_map)
    try:
        entities = directory.esef_entities([r["lei"] for r in records]) if europe else []
        found += [_lei_company(e["lei"], e["name"], None) for e in entities]
    except requests.RequestException:
        europe = False
    if not europe:
        found += _listed_abroad(records)

    target = normalize_name(query)
    if len(_together(target.split())) < 5:  # too short to tell a misspelled name from another one
        ticker_map = {}
    starts: dict[str, tuple[str, dict]] = {}
    for ticker, match in ticker_map.items():
        for start in _starts(normalize_name(match["name"]), target):
            starts.setdefault(start, (ticker, match))
    found += [_sec_company(*starts[start]) for start in difflib.get_close_matches(
        _together(target.split()), starts, n=3, cutoff=0.8)]
    return _with_figures(list({c.company_id: c for c in found}.values()), directory, europe)


def _describe(company: Company) -> str:
    if company.cik:
        return f"{company.name}: {company.ticker} (US filings)"
    return f"{company.name}: {company.lei} (European filings)"
