import pytest

from ifrsflow.resolver import CompanyNotFoundError, resolve

TICKER_MAP = {
    "AAPL": {"cik": "0000320193", "name": "Apple Inc."},
    "MSFT": {"cik": "0000789019", "name": "Microsoft Corp"},
}


def test_resolves_ticker():
    c = resolve("AAPL", TICKER_MAP)
    assert c.cik == "0000320193"
    assert c.ticker == "AAPL"
    assert c.name == "Apple Inc."


def test_ignores_case_and_whitespace():
    assert resolve("  aapl ", TICKER_MAP).cik == "0000320193"


def test_unknown_ticker_raises():
    with pytest.raises(CompanyNotFoundError):
        resolve("ZZZZ", TICKER_MAP)