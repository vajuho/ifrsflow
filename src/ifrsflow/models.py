from __future__ import annotations

from dataclasses import dataclass
from datetime import date


# Downloaded data is missing or cannot be read
class SourceDataError(RuntimeError):
    pass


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


@dataclass(frozen=True)
class Fact:
    filing_id: str
    form: str
    filed_date: date
    tag: str
    start: date | None  # None for instants (balances)
    end: date  # inclusive
    value: float
    unit: str
