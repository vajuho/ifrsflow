"""European IFRS annual reports (ESEF) from filings.xbrl.org, which publishes
each filing converted to xBRL-JSON.

Raw layout:
    data/raw/esef/<LEI>/index.json      filing metadata as returned by the API
    data/raw/esef/<LEI>/<fxo_id>.json   one untouched xBRL-JSON per filing

A period often has several filings: language versions, sometimes weeks apart, and
interim reports. The metadata does not tell which are annual reports and can give the
wrong period (Grieg Seafood's 2024 report is listed under 2025), so the period is read
from the report itself.
"""
from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import requests

from ifrsflow.files import write_file
from ifrsflow.http import HttpClient, default_client
from ifrsflow.models import Company, RawFiling, SourceDataError
from ifrsflow.progress import waiting

BASE_URL = "https://filings.xbrl.org"
MIN_ANNUAL_DAYS, MAX_ANNUAL_DAYS = 350, 380  # a 52- or 53-week year is still a year
log = logging.getLogger(__name__)


def candidates(filings: list[dict]) -> dict[str, list[dict]]:
    """Listed period end -> its filings, the one to prefer first: the earliest filed, then
    the one with fewest validation errors. Filings without an xBRL-JSON (failed
    conversions) or without any date are left out."""
    usable = [f for f in filings if f["attributes"].get("json_url") and _stamp(f["attributes"])]
    usable.sort(key=lambda f: (filed_date(f["attributes"]), f["attributes"].get("error_count") or 0,
                               f["attributes"]["fxo_id"]))
    out: dict[str, list[dict]] = defaultdict(list)
    for f in usable:
        out[f["attributes"]["period_end"]].append(f)
    return dict(sorted(out.items()))


def filed_date(attrs: dict) -> str:
    """Publication date, else when filings.xbrl.org added the filing. The
    fallback is never earlier than the real publication, so it cannot
    introduce look-ahead bias."""
    return _stamp(attrs)[:10]


def _stamp(attrs: dict) -> str | None:
    return attrs.get("published") or attrs.get("date_added") or attrs.get("processed")


def oim_date(stamp: str, is_end: bool) -> date:
    """Parse an xBRL-JSON date. Ends and instants at midnight are exclusive:
    2025-01-01T00:00:00 means the close of 2024-12-31."""
    day, _, clock = stamp.partition("T")
    d = date.fromisoformat(day)
    if is_end and clock.startswith("00:00"):
        return d - timedelta(days=1)
    return d


def annual_period(payload: dict) -> date | None:
    """The end of the fiscal year the report covers, or None for an interim report.
    Interim reports can show a full year too (the last 12 months, or Carlsberg's previous
    year), but they also have many figures for a shorter period ending then or later."""
    annual: Counter[date] = Counter()
    shorter: Counter[date] = Counter()
    for fact in payload.get("facts", {}).values():
        start, sep, end = fact.get("dimensions", {}).get("period", "").partition("/")
        if sep:
            last = oim_date(end, is_end=True)
            days = (last - oim_date(start, is_end=False)).days
            if MIN_ANNUAL_DAYS <= days <= MAX_ANNUAL_DAYS:
                annual[last] += 1
            elif 0 < days < MIN_ANNUAL_DAYS:
                shorter[last] += 1
    if not annual:
        return None
    # the 2024 report of Grieg Seafood has a single fact for 2025, so one is not enough
    last = max(end for end, n in annual.items() if n > max(annual.values()) / 10)
    later = sum(n for end, n in shorter.items() if end > last)
    # an annual report can have a fourth quarter, or a stray fact after the year end
    return None if shorter[last] > annual[last] or later > annual[last] / 10 else last


def _is_interim(period: str, annual: list[str], listed: list[str]) -> bool:
    """Whether a report can be skipped by its date alone: it is not from the time of year
    of a known annual report, and one from that time of year precedes it by under a year.
    Novo Nordisk lists 18 quarterly reports among its annual ones."""
    def same_season(a: str, b: str) -> bool:
        days = abs((date.fromisoformat(a) - date.fromisoformat(b)).days) % 365
        return min(days, 365 - days) <= 20

    if not annual or any(same_season(period, a) for a in annual):
        return False
    return any(same_season(p, a) and
               0 < (date.fromisoformat(period) - date.fromisoformat(p)).days < MIN_ANNUAL_DAYS
               for p in listed for a in annual)


def annual_reports(index: dict, folder: Path) -> list[tuple[date, dict, dict]]:
    """The downloaded annual reports as (fiscal year end, metadata, content), one per year:
    the preferred copy of each. Restated figures still arrive as comparatives in the next
    year's report."""
    best: dict[date, tuple[dict, dict]] = {}
    skipped = set(index.get("skipped", []))  # not downloaded, on purpose
    for period, filings in candidates(index["filings"]).items():
        paths = [(f["attributes"], folder / f"{f['attributes']['fxo_id']}.json") for f in filings]
        present = [(a, p) for a, p in paths if p.exists()]
        if not present and not all(a["fxo_id"] in skipped for a, _ in paths):
            raise SourceDataError(f"the report for {period} is missing from {folder}; run fetch "
                                  "again without --offline")
        for attrs, path in present:
            payload = _read(path)
            if payload is None:
                raise SourceDataError(f"{path} is damaged; run fetch again without --offline")
            end = annual_period(payload)
            if end and (end not in best or filed_date(attrs) < filed_date(best[end][0])):
                best[end] = (attrs, payload)
    return [(end, *best[end]) for end in sorted(best)]


def _read(path: Path) -> dict | None:
    """The report, or None if the file is missing or damaged."""
    try:
        payload = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


class EsefSource:
    name = "esef"

    def __init__(self, raw_dir: Path = Path("data/raw/esef"),
                 http: HttpClient | None = None) -> None:
        self.raw_dir = Path(raw_dir)
        self._http = http

    def can_handle(self, company: Company) -> bool:
        return company.lei is not None and company.cik is None

    def fetch(self, company: Company, offline: bool = False) -> RawFiling:
        folder = self.raw_dir / company.lei
        index_path = folder / "index.json"
        raw = RawFiling(company.company_id, self.name, str(index_path))
        if offline:
            if not index_path.exists():
                raise FileNotFoundError(f"no downloaded ESEF data at {index_path}")
            return raw

        http = self._http or default_client()
        with waiting(f"looking for reports by {company.name}", keep=False):
            filings = self._list_filings(http, company.lei)
        if not filings:
            raise LookupError(f"filings.xbrl.org has no reports by {company.name} ({company.lei}). "
                              "If it is also listed in the US, try its US ticker")
        skipped = []
        annual: list[str] = []  # listed period ends of the annual reports found so far
        by_period = candidates(filings)
        # most fiscal years end in December, so start there
        for period in sorted(by_period, key=lambda p: (p[5:7] == "12", p), reverse=True):
            ids = [f["attributes"]["fxo_id"] for f in by_period[period]]
            if _is_interim(period, annual, list(by_period)):
                skipped += ids
                continue
            for f in by_period[period]:  # the next one only if this is not the annual report
                payload = self._report(http, f["attributes"], folder, company.name)
                if payload is None:
                    skipped.append(f["attributes"]["fxo_id"])
                elif str(annual_period(payload)) == period:
                    annual.append(period)
                    break
        index = {"lei": company.lei, "filings": filings, "skipped": skipped}
        write_file(index_path, json.dumps(index, indent=1).encode())
        return raw

    @staticmethod
    def _report(http: HttpClient, attrs: dict, folder: Path, name: str) -> dict | None:
        """One report: the file downloaded earlier (published filings do not change), else
        a new download. None if the site does not have it."""
        target = folder / f"{attrs['fxo_id']}.json"
        payload = _read(target)
        if payload is None:
            try:
                with waiting(f"downloading {name}, report for {attrs['period_end']}"):
                    resp = http.get(BASE_URL + attrs["json_url"])
            except requests.HTTPError as exc:
                if exc.response is None or exc.response.status_code != 404:
                    raise
                log.warning("filings.xbrl.org lists %s but does not have it", attrs["fxo_id"])
                return None
            payload = resp.json()  # a broken download is not saved
            write_file(target, resp.content)
        return payload

    @staticmethod
    def _list_filings(http: HttpClient, lei: str) -> list[dict]:
        url = f"{BASE_URL}/api/entities/{lei}/filings"
        params = {"page[size]": 100}
        out: list[dict] = []
        while url:
            try:
                data = http.get_json(url, params=params)
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    return []
                raise
            out.extend(data["data"])
            nxt = data.get("links", {}).get("next")
            url = (nxt if nxt.startswith("http") else BASE_URL + nxt) if nxt else None
            params = None
        return out
