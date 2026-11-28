from __future__ import annotations

from typing import Protocol

from ifrsflow.models import Company, RawFiling


class Source(Protocol):
    name: str

    def can_handle(self, company: Company) -> bool:
        """Return True if this source can provide data for the company."""
        ...

    def fetch(self, company: Company) -> RawFiling:
        """Fetch raw data, store it untouched under data/raw/, return a RawFiling."""
        ...
