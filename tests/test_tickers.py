import pytest

from ifrsflow.resolver import (
    AmbiguousCompanyError,
    CompanyNotFoundError,
    normalize_name,
    resolve,
    search_word,
)

TICKER_MAP = {
    "AAPL": {"cik": "0000320193", "name": "Apple Inc."},
    "MSFT": {"cik": "0000789019", "name": "Microsoft Corp"},
    "NOK": {"cik": "0000924613", "name": "NOKIA CORP"},
}
NOKIA_LEI = "549300A0JPRWG1KI7U06"
APPLE_LEI = "HWUPKR0MPOU8FGXBT394"


LEI_RECORDS = {
    NOKIA_LEI: {"lei": NOKIA_LEI, "name": "Nokia Oyj", "country": "FI"},
    APPLE_LEI: {"lei": APPLE_LEI, "name": "Apple Inc.", "country": "US"},
}
ISINS = {"FI0009000681": [LEI_RECORDS[NOKIA_LEI]], "US0378331005": [LEI_RECORDS[APPLE_LEI]]}
ESEF_ENTITIES = [
    {"lei": NOKIA_LEI, "name": "Nokia Oyj"},
    {"lei": "743700YQIO8Y4L4WKR40", "name": "Nokian Renkaat Oyj"},
    {"lei": "KONE00000000000000XX", "name": "KONE Oyj"},
]


class FakeDirectory:
    def lei_record(self, lei):
        return LEI_RECORDS.get(lei)

    def leis_for_isin(self, isin):
        return ISINS.get(isin, [])

    def search_esef_entities(self, name):
        return [e for e in ESEF_ENTITIES if search_word(name) in e["name"].lower()]


def _resolve(q):
    return resolve(q, TICKER_MAP, FakeDirectory())


def test_resolves_ticker():
    c = _resolve("AAPL")
    assert c.cik == "0000320193"
    assert c.ticker == "AAPL"
    assert c.name == "Apple Inc."
    assert c.company_id == "cik:0000320193"


def test_ignores_case_and_whitespace():
    assert _resolve("  aapl ").cik == "0000320193"


def test_unknown_ticker_raises():
    with pytest.raises(CompanyNotFoundError):
        _resolve("ZZZZ")


def test_resolves_european_lei():
    c = _resolve(NOKIA_LEI)
    assert (c.company_id, c.name, c.country, c.cik) == (
        f"lei:{NOKIA_LEI}", "Nokia Oyj", "FI", None)


def test_us_lei_maps_to_sec_filer():
    c = _resolve(APPLE_LEI)
    assert c.company_id == "cik:0000320193" and c.lei == APPLE_LEI


def test_resolves_isin():
    assert _resolve("FI0009000681").lei == NOKIA_LEI
    apple = _resolve("US0378331005")
    assert apple.cik == "0000320193" and apple.isin == "US0378331005"


def test_unknown_isin_raises():
    with pytest.raises(CompanyNotFoundError):
        _resolve("DE0000000001")


def test_resolves_name():
    assert _resolve("KONE").lei == "KONE00000000000000XX"
    assert _resolve("microsoft").cik == "0000789019"


def test_exact_name_beats_partial_matches():
    # "Nokia" partially matches Nokian Renkaat and the SEC filer NOKIA CORP;
    # normalized "nokia" equals both "Nokia Oyj" and "NOKIA CORP" -> ambiguous
    with pytest.raises(AmbiguousCompanyError) as exc:
        _resolve("Nokia")
    assert len(exc.value.candidates) == 2


def test_names_that_only_contain_the_query_are_suggested():
    # "KONE" used to match NewtekOne, Inc.
    tickers = {"NEWT": {"cik": "0001587987", "name": "NewtekOne, Inc."},
               "MSI": {"cik": "0000068505", "name": "Motorola Solutions, Inc."}}
    assert resolve("KONE Corporation", tickers, FakeDirectory()).name == "KONE Oyj"
    with pytest.raises(AmbiguousCompanyError, match="Motorola Solutions, Inc.: MSI"):
        resolve("Motorola", tickers, FakeDirectory())
    with pytest.raises(CompanyNotFoundError, match="No company found"):
        resolve("Newtek", tickers, FakeDirectory())


@pytest.mark.parametrize(("name", "expected"), [
    ("Apple Inc.", "apple"), ("Nokia Oyj", "nokia"), ("Novo Nordisk A/S", "novo nordisk"),
    ("NOVO NORDISK A S", "novo nordisk"), ("Enel S.p.A.", "enel"), ("Aktiebolaget Volvo", "volvo"),
    ("Ørsted A/S", "orsted"), ("Société Générale S.A.", "societe generale"),
    ("Telefonaktiebolaget LM Ericsson (publ)", "telefonaktiebolaget lm ericsson"),
    ("The Company", "the company"), ("Novo Holdings A/S", "novo holdings"), ("ΟΤΕ", "οτε"),
])
def test_normalize_name(name, expected):
    assert normalize_name(name) == expected
