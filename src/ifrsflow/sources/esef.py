"""European IFRS annual reports (ESEF) from filings.xbrl.org, which publishes
each filing converted to xBRL-JSON.

Raw layout:
    data/raw/esef/<LEI>/index.json      filing metadata as returned by the API
    data/raw/esef/<LEI>/<fxo_id>.json   one untouched xBRL-JSON per filing
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ifrsflow.http import HttpClient, default_client
from ifrsflow.models import Company, RawFiling

BASE_URL = "https://filings.xbrl.org"


def select_filings(filings: list[dict]) -> list[dict]:
    """One filing per reporting period, ordered by period.

    Filings without an xBRL-JSON (failed conversions) or without any date are
    dropped. The same
    report is often filed in several languages, sometimes weeks apart and some
    without a publication date, so only the earliest-filed copy of each period is
    kept (fewer validation errors breaks ties). Restated figures still arrive
    as comparatives in the next year's report.
    """
    best: dict[str, dict] = {}
    usable = (f for f in filings
              if f["attributes"].get("json_url") and _stamp(f["attributes"]))
    for f in sorted(usable, key=lambda f: (filed_date(f["attributes"]),
                                           f["attributes"].get("error_count") or 0,
                                           f["attributes"]["fxo_id"])):
        best.setdefault(f["attributes"]["period_end"], f)
    return [best[period] for period in sorted(best)]


def filed_date(attrs: dict) -> str:
    """Publication date, else when filings.xbrl.org added the filing. The
    fallback is never earlier than the real publication, so it cannot
    introduce look-ahead bias."""
    return _stamp(attrs)[:10]


def _stamp(attrs: dict) -> str | None:
    return attrs.get("published") or attrs.get("date_added") or attrs.get("processed")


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
        if offline:
            if not index_path.exists():
                raise FileNotFoundError(f"No cached ESEF data at {index_path}")
            fetched_at = datetime.fromtimestamp(index_path.stat().st_mtime, tz=timezone.utc)
            return RawFiling(company.company_id, self.name, fetched_at, str(index_path))

        http = self._http or default_client()
        filings = self._list_filings(http, company.lei)
        if not filings:
            raise LookupError(f"filings.xbrl.org has no filings for LEI {company.lei}")
        folder.mkdir(parents=True, exist_ok=True)
        for f in select_filings(filings):
            target = folder / f"{f['attributes']['fxo_id']}.json"
            if not target.exists():  # published filings do not change
                resp = http.get(BASE_URL + f["attributes"]["json_url"])
                target.write_bytes(resp.content)
        index_path.write_text(json.dumps({"lei": company.lei, "filings": filings}, indent=1))
        return RawFiling(company.company_id, self.name, datetime.now(timezone.utc),
                         str(index_path))

    @staticmethod
    def _list_filings(http: HttpClient, lei: str) -> list[dict]:
        url = f"{BASE_URL}/api/entities/{lei}/filings"
        params = {"page[size]": 100}
        out: list[dict] = []
        while url:
            data = http.get_json(url, params=params)
            out.extend(data["data"])
            nxt = data.get("links", {}).get("next")
            url = (nxt if nxt.startswith("http") else BASE_URL + nxt) if nxt else None
            params = None
        return out
