from __future__ import annotations

from typing import Protocol

from ifrsflow.models import Company, RawFiling


class Source(Protocol):
    name: str

    def can_handle(self, company: Company) -> bool: ...

    def fetch(self, company: Company, offline: bool = False) -> RawFiling:
        """Store the raw payload untouched under data/raw/ (offline: reuse it)."""
        ...
