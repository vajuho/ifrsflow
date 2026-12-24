"""SEC EDGAR (US filers, plus foreign companies filing 20-F/40-F).

The XBRL company facts API returns every fact a company has reported, each
tagged with the accession number and filing date it came from.
"""
from __future__ import annotations

from pathlib import Path

import requests

from ifrsflow.files import write_file
from ifrsflow.http import HttpClient, default_client
from ifrsflow.models import Company, RawFiling
from ifrsflow.progress import waiting

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


class EdgarSource:
    name = "edgar"

    def __init__(self, raw_dir: Path = Path("data/raw/edgar"),
                 http: HttpClient | None = None) -> None:
        self.raw_dir = Path(raw_dir)
        self._http = http

    def can_handle(self, company: Company) -> bool:
        return company.cik is not None

    def fetch(self, company: Company, offline: bool = False) -> RawFiling:
        path = self.raw_dir / f"{company.cik}.json"
        if offline:
            if not path.exists():
                raise FileNotFoundError(f"no downloaded EDGAR data at {path}")
        else:
            http = self._http or default_client()
            try:
                with waiting(f"downloading {company.name} from SEC EDGAR"):
                    resp = http.get(COMPANYFACTS_URL.format(cik=company.cik))
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    raise LookupError(f"SEC EDGAR has no figures for {company.name}") from None
                raise
            resp.json()  # a broken download must not replace a good file
            write_file(path, resp.content)
        return RawFiling(company.company_id, self.name, str(path))
