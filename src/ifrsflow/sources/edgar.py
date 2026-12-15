"""SEC EDGAR (US filers, plus foreign private issuers filing 20-F/40-F).

The XBRL company facts API returns every fact a company has reported, each
tagged with the accession number and filing date it came from.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ifrsflow.http import HttpClient, default_client
from ifrsflow.models import Company, RawFiling

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


class EdgarSource:
    name = "edgar"

    def __init__(self, raw_dir: Path = Path("data/raw/edgar"),
                 http: HttpClient | None = None) -> None:
        self.raw_dir = Path(raw_dir)
        self._http = http

    def can_handle(self, company: Company) -> bool:
        return company.cik is not None

    def raw_path(self, company: Company) -> Path:
        return self.raw_dir / f"{company.cik}.json"

    def fetch(self, company: Company, offline: bool = False) -> RawFiling:
        path = self.raw_path(company)
        if offline:
            if not path.exists():
                raise FileNotFoundError(f"No cached EDGAR data at {path}")
            fetched_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        else:
            http = self._http or default_client()
            resp = http.get(COMPANYFACTS_URL.format(cik=company.cik))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(resp.content)
            fetched_at = datetime.now(timezone.utc)
        return RawFiling(company_id=company.company_id, source=self.name,
                         fetched_at=fetched_at, path=str(path))
