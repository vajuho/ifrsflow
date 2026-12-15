import json
from datetime import date

import pytest

from ifrsflow.models import Company
from ifrsflow.pipeline import ingest
from ifrsflow.sources import pick_source
from ifrsflow.sources.edgar import EdgarSource
from ifrsflow.sources.esef import EsefSource, filed_date, select_filings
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

    def get(self, url, params=None):
        self.calls.append(url)
        return FakeResponse(self.routes[url])

    def get_json(self, url, params=None):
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


def test_select_filings_dedupes_language_versions():
    filings = [
        _filing("A-2023-FI-0", "2023-12-31", "2024-03-01 08:00:00"),
        _filing("A-2023-FI-1", "2023-12-31", "2024-03-01 09:00:00", errors=3),
        _filing("A-2023-FI-2", "2023-12-31", "2024-03-01 09:00:00", json_url=None),
        _filing("A-2023-GB-0", "2023-12-31", None),  # English copy, only date_added (2030)
        _filing("A-2024-FI-0", "2024-12-31", None),
    ]
    picked = [f["attributes"]["fxo_id"] for f in select_filings(filings)]
    assert picked == ["A-2023-FI-0", "A-2024-FI-0"]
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
    ticker_map = {"TEST": {"cik": "0000000001", "name": "Test Corp"}}
    res = ingest("test", con, ticker_map=ticker_map, sources=[src])
    again = ingest("test", con, ticker_map=ticker_map, sources=[src], offline=True)
    assert res.rows == again.rows
    assert res.company.accounting_standard == "US-GAAP"
    assert con.execute("SELECT count(*) FROM financials").fetchone()[0] == res.rows
    # the fixture's 2023 10-K only reports revenue
    assert [(f["check_name"], f["filing_id"]) for f in res.failures] == [
        ("has_total_assets", "edgar:0000000001-24-000001")]
    latest = con.execute("SELECT max(period_end) FROM financials_latest").fetchone()[0]
    assert latest == date(2024, 12, 31)


def test_select_filings_drops_undated_filings():
    undated = _filing("A-2023-FI-0", "2023-12-31", None)
    undated["attributes"]["date_added"] = None
    assert select_filings([undated]) == []
