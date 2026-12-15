from __future__ import annotations

from ifrsflow.models import Company
from ifrsflow.sources.base import Source
from ifrsflow.sources.edgar import EdgarSource
from ifrsflow.sources.esef import EsefSource


def default_sources() -> list[Source]:
    return [EdgarSource(), EsefSource()]


def pick_source(company: Company, sources: list[Source] | None = None) -> Source:
    if sources is None:
        sources = default_sources()
    for source in sources:
        if source.can_handle(company):
            return source
    raise LookupError(f"No source can provide data for {company.name} ({company.company_id})")
