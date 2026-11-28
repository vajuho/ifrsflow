from __future__ import annotations

import json
from pathlib import Path

from ifrsflow.models import Company

DEFAULT_TICKER_FILE = Path("data/raw/edgar/company_tickers.json")


class CompanyNotFoundError(Exception):
    """Raised when a query matches no known company."""

def load_ticker_map(path: Path = DEFAULT_TICKER_FILE) -> dict[str, dict[str, str]]:
    raw = json.loads(Path(path).read_text())
    ticker_map: dict[str, dict[str, str]] = {}
    for entry in raw.values():
        ticker = entry["ticker"].upper()
        ticker_map.setdefault(
            ticker,
            {"cik": str(entry["cik_str"]).zfill(10), "name": entry["title"]},
        )
    return ticker_map


def resolve(query: str, ticker_map: dict | None = None) -> Company:
    if ticker_map is None:
        ticker_map = load_ticker_map()
    ticker = query.strip().upper()
    match = ticker_map.get(ticker)
    if match is None:
        raise CompanyNotFoundError(f"No company found for ticker {query!r}")
    return Company(
        company_id=f"cik:{match['cik']}",
        name=match["name"],
        ticker=ticker,
        country="US",
        cik=match["cik"],
    )