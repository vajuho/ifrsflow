from __future__ import annotations

from ifrsflow.models import Company


def resolve(query: str) -> Company:
    """Turn a name / ticker / ISIN into a Company with a stable internal id.

    TODO (you): start with tickers via the SEC ticker->CIK file. Decide how
    to handle ambiguous matches (raise an error, do not guess).
    """
    raise NotImplementedError
