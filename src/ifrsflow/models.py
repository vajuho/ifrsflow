from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Company:
    company_id: str                      # internal key; prefer LEI/ISIN over ticker
    name: str
    ticker: str | None = None
    country: str | None = None
    cik: str | None = None               # SEC identifier
    lei: str | None = None
    isin: str | None = None
    accounting_standard: str | None = None   # "US-GAAP" | "IFRS"


@dataclass(frozen=True)
class RawFiling:
    company_id: str
    source: str                          # e.g. "edgar", "esef"
    fetched_at: datetime
    path: str                            # where the untouched raw payload is stored
