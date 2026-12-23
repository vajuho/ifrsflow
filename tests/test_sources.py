import json
from datetime import date

import pytest
import requests

from ifrsflow.models import Company, SourceDataError
from ifrsflow.normalize import normalize
from ifrsflow.pipeline import find_company, ingest, stored_company
from ifrsflow.resolver import CompanyNotFoundError
from ifrsflow.sources import pick_source
from ifrsflow.sources.edgar import EdgarSource
from ifrsflow.sources.esef import EsefSource, annual_period, candidates, filed_date
from ifrsflow.storage import init_db

US = Company(company_id="cik:0000000001", name="Test Corp", cik="0000000001")
EU = Company(company_id="lei:LEI", name="Euro Oyj", lei="LEI")


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.content = json.dumps(payload).encode()

    def json(self):
        return self.payload


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, retries=None):
        self.calls.append(url)
        reply = self.routes[url]
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(reply)

    def get_json(self, url, params=None, retries=None):
        return self.get(url, params).json()


def _filing(fxo, period, published, json_url="/x.json", errors=0):
    return {"attributes": {"fxo_id": fxo, "period_end": period, "published": published,
                           "date_added": "2030-01-01 00:00:00", "json_url": json_url,
                           "error_count": errors}}


def test_routing():
    assert pick_source(US).name == "edgar"
    assert pick_source(EU).name == "esef"
    with pytest.raises(LookupError):
        pick_source(Company(company_id="x", name="No ids"))


def test_the_earliest_copy_of_a_period_is_preferred():
    filings = [
        _filing("A-2023-FI-0", "2023-12-31", "2024-03-01 08:00:00"),
        _filing("A-2023-FI-1", "2023-12-31", "2024-03-01 09:00:00", errors=3),
        _filing("A-2023-FI-2", "2023-12-31", "2024-03-01 09:00:00", json_url=None),
        _filing("A-2023-GB-0", "2023-12-31", None),  # English copy, only date_added (2030)
        _filing("A-2024-FI-0", "2024-12-31", None),
    ]
    order = {period: [f["attributes"]["fxo_id"] for f in fs]
             for period, fs in candidates(filings).items()}
    assert order == {"2023-12-31": ["A-2023-FI-0", "A-2023-FI-1", "A-2023-GB-0"],
                     "2024-12-31": ["A-2024-FI-0"]}
    assert filed_date(filings[-1]["attributes"]) == "2030-01-01"


def test_edgar_fetch_stores_raw_and_offline_reuses_it(tmp_path, edgar_payload):
    url = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"
    http = FakeHttp({url: edgar_payload})
    src = EdgarSource(raw_dir=tmp_path, http=http)
    raw = src.fetch(US)
    assert json.loads((tmp_path / "0000000001.json").read_text()) == edgar_payload
    assert raw.path == str(tmp_path / "0000000001.json")
    src.fetch(US, offline=True)
    assert http.calls == [url]


def test_esef_fetch_downloads_each_filing_once(tmp_path, xbrl_json_payload):
    listing = {"data": [_filing("LEI-2024-12-31-ESEF-FI-0", "2024-12-31",
                                "2025-03-01 08:00:00", json_url="/LEI/r.json")],
               "links": {"next": None}}
    http = FakeHttp({
        "https://filings.xbrl.org/api/entities/LEI/filings": listing,
        "https://filings.xbrl.org/LEI/r.json": xbrl_json_payload,
    })
    src = EsefSource(raw_dir=tmp_path, http=http)
    src.fetch(EU)
    src.fetch(EU)
    assert http.calls.count("https://filings.xbrl.org/LEI/r.json") == 1
    assert (tmp_path / "LEI" / "LEI-2024-12-31-ESEF-FI-0.json").exists()


def test_ingest_end_to_end(tmp_path, edgar_payload):
    url = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"
    src = EdgarSource(raw_dir=tmp_path, http=FakeHttp({url: edgar_payload}))
    con = init_db(":memory:")
    res = ingest(US, con, sources=[src])
    again = ingest(US, con, sources=[src], offline=True)
    assert res.rows == again.rows
    assert res.company.accounting_standard == "US-GAAP"
    assert con.execute("SELECT count(*) FROM financials").fetchone()[0] == res.rows
    # the fixture's 2023 10-K only reports revenue
    assert [(f["check_name"], f["filing_id"]) for f in res.failures] == [
        ("has_total_assets", "edgar:1:0000000001-24-000001")]
    latest = con.execute("SELECT max(period_end) FROM financials_latest").fetchone()[0]
    assert latest == date(2024, 12, 31)


def test_undated_filings_are_dropped():
    undated = _filing("A-2023-FI-0", "2023-12-31", None)
    undated["attributes"]["date_added"] = None
    assert candidates([undated]) == {}


LISTING = "https://filings.xbrl.org/api/entities/LEI/filings"


def _report(year, months=12, twelve_month_facts=1):
    """A report for the period ending in December, or June for a half-year report."""
    end = f"{year + 1}-01-01T00:00:00" if months == 12 else f"{year}-07-01T00:00:00"
    start = f"{year}-01-01T00:00:00"

    def fact(concept, period, value):
        return {"value": str(value), "dimensions": {
            "concept": f"ifrs-full:{concept}", "entity": "scheme:LEI", "period": period,
            "unit": "iso4217:EUR"}}

    facts = {f"a{i}": fact(c, f"{start}/{end}", year + i)
             for i, c in enumerate(["Revenue", "ProfitLoss", "GrossProfit"])}
    facts["assets"] = fact("Assets", end, 5000)
    if months == 6:  # an interim report that also shows the last 12 months
        for i in range(twelve_month_facts):
            facts[f"r{i}"] = fact("Revenue", f"{year - 1}-07-01T00:00:00/{end}", 1)
    return {"facts": facts}


def _not_found():
    resp = requests.Response()
    resp.status_code = 404
    return requests.HTTPError("404", response=resp)


def test_annual_period():
    assert annual_period(_report(2024)) == date(2024, 12, 31)
    assert annual_period(_report(2024, months=6)) is None
    assert annual_period(_report(2024, months=6, twelve_month_facts=0)) is None
    # Carlsberg's half-year reports show the whole previous year
    half_year = _report(2025, months=6, twelve_month_facts=0)
    half_year["facts"] |= {f"p{k}": v for k, v in _report(2024)["facts"].items()}
    assert annual_period(half_year) is None


def test_the_period_is_read_from_the_report(tmp_path):
    # Grieg Seafood: the report for 2024 is listed under 2025, before the one for 2025.
    # The first filing listed under 2023 is an interim report.
    # The 2024 report also has one fact with a wrong date in 2025.
    g0 = _report(2024)
    g0["facts"] |= {f"n{i}": {**f, "dimensions": {**f["dimensions"], "concept": f"x:N{i}"}}
                    for i in range(20) for f in [g0["facts"]["a0"]]}
    g0["facts"]["stray"] = _report(2025)["facts"]["a0"]
    http = FakeHttp({
        LISTING: {"data": [
            _filing("G-0", "2025-12-31", "2025-04-28 08:00:00", json_url="/g0.json"),
            _filing("G-1", "2025-12-31", "2026-03-27 08:00:00", json_url="/g1.json"),
            _filing("H-0", "2023-12-31", "2024-01-30 08:00:00", json_url="/h0.json"),
            _filing("H-1", "2023-12-31", "2024-03-30 08:00:00", json_url="/h1.json"),
            _filing("H-2", "2023-12-31", "2024-03-31 08:00:00", json_url="/h2.json"),
        ]},
        "https://filings.xbrl.org/g0.json": g0,
        "https://filings.xbrl.org/g1.json": _report(2025),
        "https://filings.xbrl.org/h0.json": _report(2023, months=6),
        "https://filings.xbrl.org/h1.json": _report(2023),
    })
    rows = normalize(EsefSource(raw_dir=tmp_path, http=http).fetch(EU))
    revenue = {r["fiscal_year"]: (r["value"], r["filing_id"]) for r in rows if r["item"] == "revenue"}
    assert revenue == {2023: (2023, "esef:H-1"), 2024: (2024, "esef:G-0"),
                       2025: (2025, "esef:G-1")}
    assert "https://filings.xbrl.org/h2.json" not in http.calls  # a copy that is not needed


def test_damaged_and_missing_files(tmp_path):
    http = FakeHttp({LISTING: {"data": [
        _filing("A", "2023-12-31", "2024-03-01 08:00:00", json_url="/a.json"),
        _filing("B", "2024-12-31", "2025-03-01 08:00:00", json_url="/b.json")]},
        "https://filings.xbrl.org/a.json": _not_found(),  # listed, but not there
        "https://filings.xbrl.org/b.json": _report(2024)})
    src = EsefSource(raw_dir=tmp_path, http=http)
    raw = src.fetch(EU)
    assert {r["fiscal_year"] for r in normalize(raw)} == {2024}
    report = tmp_path / "LEI" / "B.json"
    report.write_text('{"facts": {')
    with pytest.raises(SourceDataError, match="damaged"):
        normalize(src.fetch(EU, offline=True))
    normalize(src.fetch(EU))  # downloads the damaged file again
    report.unlink()
    with pytest.raises(SourceDataError, match="missing"):  # or its figures would be deleted
        normalize(src.fetch(EU, offline=True))


def test_no_figures_stores_nothing(tmp_path):
    url = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"
    con = init_db(":memory:")
    src = EdgarSource(raw_dir=tmp_path, http=FakeHttp({url: {"facts": {}}}))
    with pytest.raises(LookupError, match="no annual-report figures"):
        ingest(US, con, sources=[src])
    assert con.execute("SELECT count(*) FROM companies").fetchone()[0] == 0
    missing = EdgarSource(raw_dir=tmp_path, http=FakeHttp({url: _not_found()}))
    with pytest.raises(LookupError, match="no figures for Test Corp"):
        missing.fetch(US)


def test_stored_company_is_found_by_id_or_name(tmp_path, edgar_payload):
    url = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"
    con = init_db(":memory:")
    us = Company("cik:0000000001", "Test Corp", ticker="TST", cik="0000000001", country="US")
    src = EdgarSource(raw_dir=tmp_path, http=FakeHttp({url: edgar_payload}))
    ingest(us, con, sources=[src])
    for query in ("tst", "0000000001", "Test Corporation", "cik:0000000001"):
        assert stored_company(con, query).company_id == "cik:0000000001"
    assert stored_company(con, "Tes") is None
    # the country was a guess in earlier versions; fetching again clears it
    ingest(US, con, sources=[src])
    assert stored_company(con, "tst").country is None


def test_european_companies_work_without_sec_contact(tmp_path, monkeypatch):
    monkeypatch.setattr("ifrsflow.http.load_env", lambda: None)
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)

    class Registry:
        def lei_record(self, lei):
            return {"lei": lei, "name": "Euro Oyj", "country": "FI"}

        def search_esef_entities(self, name):
            return [{"lei": "L" * 18 + "11", "name": "Euro Oyj"}] if "uro" in name else []

    tickers = tmp_path / "tickers.json"
    found = find_company("Euro", ticker_path=tickers, directory=Registry())
    assert (found.name, found.country) == ("Euro Oyj", "FI")
    with pytest.raises(CompanyNotFoundError, match="US companies could not be searched: SEC_USER_AGENT"):
        find_company("AAPL", ticker_path=tickers, directory=Registry())
    with pytest.raises(CompanyNotFoundError, match="offline"):
        find_company("Euro", offline=True, ticker_path=tickers)


def test_interim_reports_are_not_downloaded_once_an_annual_one_is_known(tmp_path):
    def listed(day):
        return _filing(day, day, "2025-03-01 08:00:00", json_url=f"/{day}.json")

    base = "https://filings.xbrl.org/"
    http = FakeHttp({
        LISTING: {"data": [listed(d) for d in ("2022-06-30", "2023-12-31", "2024-06-30",
                                               "2024-12-31", "2025-03-31")]},
        base + "2024-12-31.json": _report(2024), base + "2023-12-31.json": _report(2023),
        # no December report precedes this one: it could be from before a change of year end
        base + "2022-06-30.json": _report(2022, months=6)})
    src = EsefSource(raw_dir=tmp_path, http=http)
    raw = src.fetch(EU)
    assert sorted(http.calls[1:]) == [base + f"{d}.json" for d in
                                      ("2022-06-30", "2023-12-31", "2024-12-31")]
    assert {r["fiscal_year"] for r in normalize(raw)} == {2023, 2024}
    assert normalize(src.fetch(EU, offline=True))  # the skipped ones are not missed
