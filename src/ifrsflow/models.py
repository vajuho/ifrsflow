from __future__ import annotations

from dataclasses import dataclass


class SourceDataError(RuntimeError):
    """Downloaded data that is missing or cannot be read."""


@dataclass(frozen=True)
class Company:
    company_id: str                      # "cik:<CIK>" or "lei:<LEI>"
    name: str
    ticker: str | None = None
    country: str | None = None
    cik: str | None = None
    lei: str | None = None
    isin: str | None = None
    accounting_standard: str | None = None   # "US-GAAP" | "IFRS"


@dataclass(frozen=True)
class RawFiling:
    company_id: str
    source: str                          # e.g. "edgar", "esef"
    path: str                            # untouched raw payload
