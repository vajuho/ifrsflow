import json
import re

import pytest
import requests

from ifrsflow.http import SlowServerError
from ifrsflow.models import Company
from ifrsflow.resolver import (
    AmbiguousCompanyError,
    CompanyNotFoundError,
    RemoteDirectory,
    normalize_name,
    resolve,
    search_pattern,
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


# SQL's ILIKE, which filings.xbrl.org uses
def like(pattern, name):
    regex = re.escape(pattern).replace("%", ".*").replace("_", ".")
    return re.fullmatch(regex, name, re.IGNORECASE)


class FakeDirectory:
    def __init__(self, entities=ESEF_ENTITIES, named=(), spelled_like=(), no_figures=(),
                 down=False, funds=()):
        self.entities, self.named, self.spelled_like = entities, list(named), list(spelled_like)
        self.no_figures, self.down, self.funds, self.brief = no_figures, down, funds, None

    def lei_record(self, lei):
        return LEI_RECORDS.get(lei)

    def leis_for_isin(self, isin):
        return ISINS.get(isin, [])

    def search_esef_entities(self, name, brief=False):
        self.brief = brief
        if self.down:
            raise SlowServerError("filings.xbrl.org is very slow")
        return [e for e in self.entities if like(search_pattern(name), e["name"])]

    def esef_entities(self, leis):
        return [e for e in self.entities if e["lei"] in leis]

    def records_named(self, name):
        return self.named

    def records_spelled_like(self, name):
        return self.spelled_like

    def with_figures(self, companies):
        return [c for c in companies if c.cik not in self.no_figures]

    def is_fund(self, symbol):
        return symbol in self.funds


def find(q):
    return resolve(q, TICKER_MAP, FakeDirectory())


def test_resolves_ticker():
    c = find("AAPL")
    assert c.cik == "0000320193"
    assert c.ticker == "AAPL"
    assert c.name == "Apple Inc."
    assert c.company_id == "cik:0000320193"


def test_ignores_case_and_whitespace():
    assert find("  aapl ").cik == "0000320193"


def test_unknown_ticker_raises():
    with pytest.raises(CompanyNotFoundError):
        find("ZZZZ")


def test_resolves_european_lei():
    c = find(NOKIA_LEI)
    assert (c.company_id, c.name, c.country, c.cik) == (
        f"lei:{NOKIA_LEI}", "Nokia Oyj", "FI", None)


def test_us_lei_maps_to_sec_filer():
    c = find(APPLE_LEI)
    assert c.company_id == "cik:0000320193" and c.lei == APPLE_LEI


def test_resolves_isin():
    assert find("FI0009000681").lei == NOKIA_LEI
    apple = find("US0378331005")
    assert apple.cik == "0000320193" and apple.isin == "US0378331005"


def test_unknown_isin_raises():
    with pytest.raises(CompanyNotFoundError):
        find("DE0000000001")


def test_resolves_name():
    assert find("KONE").lei == "KONE00000000000000XX"
    assert find("microsoft").cik == "0000789019"


def test_exact_name_beats_partial_matches():
    # "Nokia" partially matches Nokian Renkaat and the SEC filer NOKIA CORP;
    # normalized "nokia" equals both "Nokia Oyj" and "NOKIA CORP" -> ambiguous
    with pytest.raises(AmbiguousCompanyError) as exc:
        find("Nokia")
    assert len(exc.value.candidates) == 2


def test_names_that_only_contain_the_query_are_suggested():
    # "KONE" used to match NewtekOne, Inc.
    tickers = {"NEWT": {"cik": "0001587987", "name": "NewtekOne, Inc."},
               "MSI": {"cik": "0000068505", "name": "Motorola Solutions, Inc."}}
    assert resolve("KONE Corporation", tickers, FakeDirectory()).name == "KONE Oyj"
    with pytest.raises(AmbiguousCompanyError, match="Motorola Solutions, Inc.: MSI"):
        resolve("Motorola", tickers, FakeDirectory())
    with pytest.raises(AmbiguousCompanyError, match="NewtekOne, Inc.: NEWT"):
        resolve("Newtek", tickers, FakeDirectory())
    with pytest.raises(CompanyNotFoundError, match="No company found.*search.gleif.org"):
        resolve("Zzyzx", tickers, FakeDirectory())


@pytest.mark.parametrize(("name", "expected"), [
    ("Apple Inc.", "apple"), ("Nokia Oyj", "nokia"), ("Novo Nordisk A/S", "novo nordisk"),
    ("NOVO NORDISK A S", "novo nordisk"), ("Enel S.p.A.", "enel"), ("Aktiebolaget Volvo", "volvo"),
    ("Ørsted A/S", "orsted"), ("Société Générale S.A.", "societe generale"),
    ("Telefonaktiebolaget LM Ericsson (publ)", "telefonaktiebolaget lm ericsson"),
    ("The Company", "the company"), ("Novo Holdings A/S", "novo holdings"), ("ΟΤΕ", "οτε"),
])
def test_normalize_name(name, expected):
    assert normalize_name(name) == expected


HM = {"lei": "HM0000000000000000SE", "name": "H & M Hennes & Mauritz AB"}
HM_US = {"HMRZF": {"cik": "0001466593", "name": "H&M HENNES & MAURITZ AB"}}
RENKAAT = {"lei": "743700YQIO8Y4L4WKR40", "name": "Nokian Renkaat Oyj", "country": "FI",
           "listed": True}


@pytest.mark.parametrize("query", ["H&M", "H & M", "Hennes & Mauritz", "h and m"])
def test_an_ampersand_is_not_searched_as_a_word(query):
    # the US ticker has no figures behind it, so only the Swedish company is suggested
    directory = FakeDirectory([HM], no_figures={"0001466593"})
    with pytest.raises(AmbiguousCompanyError) as exc:
        resolve(query, HM_US, directory)
    assert exc.value.candidates == [f"{HM['name']}: {HM['lei']} (European filings)"]


def test_a_name_of_subsidiaries_leads_to_the_parent():
    subsidiary = {"lei": "5299003247SV0RPY6R60", "name": "NOKIAN TYRES U.S. HOLDINGS INC.",
                  "country": "US", "listed": False}
    with pytest.raises(AmbiguousCompanyError, match="Nokian Renkaat Oyj: 743700YQIO8Y4L4WKR40"):
        resolve("Nokian Tyres", TICKER_MAP, FakeDirectory(named=[subsidiary, RENKAAT]))


def test_misspelled_names_get_suggestions():
    with pytest.raises(AmbiguousCompanyError, match="Microsoft Corp: MSFT"):
        resolve("mircosoft", TICKER_MAP, FakeDirectory())
    with pytest.raises(AmbiguousCompanyError, match="Nokian Renkaat Oyj"):
        resolve("nokiam renkat", TICKER_MAP, FakeDirectory(spelled_like=[RENKAAT]))
    exxon = {"XOM": {"cik": "0002115436", "name": "ExxonMobil Holdings Corp"}}
    with pytest.raises(AmbiguousCompanyError, match="ExxonMobil Holdings Corp: XOM"):
        resolve("exxon mobil", exxon, FakeDirectory())


def test_names_typed_without_their_accents():
    entities = [{"lei": "1", "name": "Wärtsilä Oyj Abp"}, {"lei": "2", "name": "Maersk A/S"},
                {"lei": "3", "name": "A.P. MØLLER - MÆRSK A/S"}]
    directory = FakeDirectory(entities)
    assert resolve("wartsila", {}, directory).lei == "1"
    assert normalize_name("L'Oréal") == "loreal"
    notes = []  # the group is told about, since only a subsidiary has exactly this name
    assert resolve("Maersk", {}, directory, notes).lei == "2"
    assert "MÆRSK A/S: 3" in notes[0]


@pytest.mark.parametrize("query", ["brk.b", "BRK-B", "brk b", "BRK/B"])
def test_share_classes(query):
    tickers = {"BRK-B": {"cik": "0001067983", "name": "BERKSHIRE HATHAWAY INC"}}
    notes = []
    assert resolve(query, tickers, FakeDirectory(), notes).ticker == "BRK-B"
    assert notes == []


def test_a_ticker_that_does_not_look_like_the_name_is_pointed_out():
    tickers = {"SEB": {"cik": "0000088121", "name": "SEABOARD CORP"},
               "ASML": {"cik": "0000937966", "name": "ASML HOLDING NV"}}
    notes = []
    resolve("ASML", tickers, FakeDirectory(), notes)
    assert notes == []
    resolve("seb", tickers, FakeDirectory(), notes)
    assert "SEB is the US ticker of SEABOARD CORP" in notes[0]


def test_us_names_do_not_need_the_european_site():
    down = FakeDirectory(down=True)
    notes = []
    assert resolve("Microsoft", TICKER_MAP, down, notes).ticker == "MSFT"
    assert down.brief and "Microsoft Corp: MSFT" in notes[0] and "very slow" in notes[0]
    with pytest.raises(AmbiguousCompanyError, match="(?s)MSFT.*could not be searched"):
        resolve("mircosoft", TICKER_MAP, down)
    with pytest.raises(CompanyNotFoundError, match="KONE.*could not be searched.*very slow"):
        resolve("KONE", TICKER_MAP, down)
    with pytest.raises(SlowServerError):  # nothing at all was searched
        resolve("KONE", {}, down)


def test_a_european_company_of_the_same_name_is_not_forgotten():
    # Orion S.A. files in the US; Orion Oyj is a Finnish company
    tickers = {"OEC": {"cik": "0001609804", "name": "Orion S.A."}}
    oyj = {"lei": "O", "name": "Orion Oyj", "country": "FI", "listed": True}
    small = {"lei": "P", "name": "Orion Oy", "country": "FI", "listed": False}
    with pytest.raises(AmbiguousCompanyError, match="very slow") as exc:
        resolve("orion", tickers, FakeDirectory(named=[oyj, small], down=True))
    assert exc.value.candidates == ["Orion S.A.: OEC (US filings)", "Orion Oyj: O (European filings)"]
    # with no US company of the name, fetching can be tried
    assert resolve("orion", {}, FakeDirectory(named=[oyj, small], down=True)).lei == "O"


def test_when_the_european_site_is_worth_a_long_wait(monkeypatch):
    def brief(query, *named):
        directory = FakeDirectory(named=named)
        with pytest.raises(CompanyNotFoundError):
            resolve(query, TICKER_MAP, directory)
        return directory.brief

    subsidiary = {"lei": "T", "name": "Nokian Tyres s.r.o.", "country": "CZ", "listed": False}
    microsoft = {"lei": "M", "name": "Microsoft Corporation", "country": "US", "listed": True}
    assert not brief("Nokian Tyres", subsidiary, {**RENKAAT, "listed": False})
    assert brief("Nokian Tyres", subsidiary, RENKAAT)
    assert brief("LinkedIn", microsoft)
    assert brief("Zzyzx")
    directory = FakeDirectory()

    def no_answer(name):
        raise requests.ConnectionError("api.gleif.org")

    monkeypatch.setattr(directory, "records_named", no_answer)
    assert resolve("KONE", {}, directory).name == "KONE Oyj"
    assert not directory.brief


def test_the_register_suggests_companies_while_the_site_is_down():
    hm = {**HM, "country": "SE", "listed": True}
    directory = FakeDirectory(named=[hm], no_figures={"0001466593"}, down=True)
    with pytest.raises(AmbiguousCompanyError, match="could not be searched") as exc:
        resolve("Hennes & Mauritz", HM_US, directory)
    assert exc.value.candidates == [f"{HM['name']}: {HM['lei']} (European filings)"]
    with pytest.raises(AmbiguousCompanyError, match="Nokian Renkaat Oyj"):
        resolve("Nokian Tyres", TICKER_MAP, FakeDirectory(named=[RENKAAT], down=True))


def test_a_us_ticker_without_figures_does_not_compete():
    sampo = FakeDirectory([{"lei": "S", "name": "Sampo Oyj"}], no_figures={"0001"})
    assert resolve("Sampo", {"SAXPF": {"cik": "0001", "name": "Sampo OYJ"}}, sampo).lei == "S"
    eon = {"EONGY": {"cik": "0002", "name": "E.ON SE"}}
    with pytest.raises(CompanyNotFoundError, match="E.ON SE has no reports"):
        resolve("e.on", eon, FakeDirectory(no_figures={"0002"}))


def test_funds_are_not_companies():
    with pytest.raises(CompanyNotFoundError, match="VOO is a fund"):
        resolve("voo", TICKER_MAP, FakeDirectory(funds={"VOO"}))


# Answers by the start of the URL
class FakeHttp:
    def __init__(self, routes):
        self.routes, self.params = routes, []

    def get_json(self, url, params=None, retries=None, timeout=None):
        self.params.append(params)
        for start, reply in self.routes.items():
            if url.startswith(start):
                return reply
        response = requests.Response()
        response.status_code = 404
        raise requests.HTTPError("404", response=response)


def test_registers_are_read():
    def record(lei, name, others=(), parent=None, category="GENERAL"):
        links = {"links": {"lei-record": parent}} if parent else {"links": {}}
        isins = {"links": {} if parent else {"related": "..."}}
        relations = {"ultimate-parent": links, "isins": isins}
        return {"id": lei, "relationships": relations, "attributes": {"entity": {
            "category": category,
            "legalName": {"name": name}, "legalAddress": {"country": "FI"},
            "otherNames": [{"name": n} for n in others]}}}

    gleif = "https://api.gleif.org/api/v1/lei-records"
    http = FakeHttp({
        f"{gleif}/P/": {"data": record("P", "Nokian Renkaat Oyj")},
        gleif: {"data": [record("A", "Nokian Tyres s.r.o.", parent=f"{gleif}/P/"),
                         record("B", "HKFoods", ["Nokian Tyres Oy"]), record("C", "Old Nokian Tyres"),
                         record("F", "Nokian Tyres", category="FUND")]},
        "https://filings.xbrl.org/api/filings": {"data": [
            {"attributes": {"fxo_id": "743700YQIO8Y4L4WKR40-2025-12-31-ESEF-FI-0"}}]},
        "https://data.sec.gov/api/xbrl/companyconcept/CIK1/ifrs-full/": {"units": {"EUR": [
            {"form": "20-F", "filed": "2026-03-05"}]}}})
    directory = RemoteDirectory(http)
    assert [(r["lei"], r["listed"]) for r in directory.records_named("nokian tyres")] == [
        ("A", False), ("B", True), ("F", False), ("C", True), ("P", True)]
    companies = [Company("lei:1", "Nokian", lei="743700YQIO8Y4L4WKR40"),
                 Company("lei:2", "SAP", lei="S"),
                 Company("cik:1", "Nokia", cik="1"), Company("cik:2", "Sampo", cik="2")]
    assert [c.name for c in directory.with_figures(companies)] == ["Nokian", "Nokia"]
    asked = next(p for p in http.params if p and "filter" in p)
    assert json.loads(asked["filter"])[0]["val"]["val"] == ["743700YQIO8Y4L4WKR40", "S"]


def test_a_name_in_other_letters_is_kept():
    assert normalize_name("ТОВ КОМПАНІЯ III") != "iii"
