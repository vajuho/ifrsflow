import re

import pytest
import requests

from ifrsflow import cli
from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
from ifrsflow.prices import CallCounter, Eodhd, PriceSourceError
from ifrsflow.storage import init_db, upsert_company, upsert_rows


@pytest.fixture
def run(tmp_path, monkeypatch, capsys, edgar_payload):
    """Runs a command in an empty folder where Test Corp is already stored."""
    monkeypatch.chdir(tmp_path)
    company = Company("cik:1", "Test Corp", ticker="TEST", cik="1", accounting_standard="US-GAAP")
    with init_db() as con:
        upsert_company(con, company)
        upsert_rows(con, normalize_edgar(edgar_payload, "cik:1"))

    def go(*argv):
        with pytest.raises(SystemExit) as end:
            cli.main(list(argv))
        out = capsys.readouterr()
        return end.value.code, out.out, out.err
    return go


def test_excel_makes_the_workbook_and_a_prices_file(run, tmp_path):
    code, out, _ = run("excel", "test corporation")
    assert code == 0 and "saved" in out
    assert (tmp_path / "exports/TEST.xlsx").exists() and (tmp_path / "prices/TEST.csv").exists()


def test_show(run):
    code, out, _ = run("show", "TEST")
    assert code == 0 and "2024" in out and "1.50" in out  # EPS is not in millions
    assert "first one is from 2024-02-15" in run("show", "TEST", "--as-of", "2020-01-01")[0]
    assert "nothing stored" in run("show", "Unknown")[0]


def test_wrong_folder_and_wrong_options(run, tmp_path, monkeypatch):
    assert "no prices file" in run("excel", "TEST", "--prices", "nope.csv")[0]
    assert run("show", "TEST", "--as-of", "2024")[0] == 2
    assert run("excel", "TEST", "--years", "0")[0] == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    assert "project folder" in run("show", "TEST")[0]
    assert list(empty.iterdir()) == []


def test_fetch_continues_after_an_error(run, tmp_path, monkeypatch):
    def lookup(query, offline):
        request = requests.Request("GET", "https://api.gleif.org/api?x=1").prepare()
        raise requests.ConnectionError("HTTPSConnectionPool(...)", request=request)

    monkeypatch.setattr(cli, "find_company", lookup)
    (tmp_path / "list.txt").write_bytes("Ørsted\nBærum  # comment\n".encode("cp1252"))
    code, _, err = run("fetch", "--file", "list.txt")
    assert code == 1
    assert "error: Ørsted: could not reach api.gleif.org" in err and "error: Bærum:" in err


class FakeEodhd(Eodhd):
    """Counts calls like the real one, without the internet."""

    def __init__(self, limit=20, error=None):
        super().__init__("key", http=object(), counter=CallCounter(None, limit), raw_dir=None)
        self.error = error

    def _get(self, path, params, save_as):
        self.counter.take()
        if self.error:
            raise self.error
        return [] if path.startswith("splits") else [{"date": "2024-12-31", "close": 25.0}]


@pytest.fixture
def fetch(run, monkeypatch):
    """`fetch` for the stored company, with this EODHD."""
    monkeypatch.setattr(cli, "ingest", lambda company, con, offline: cli.IngestResult(
        company, "edgar", 2, 10))

    def go(eodhd, *argv):
        monkeypatch.setattr(cli, "_eodhd", lambda: eodhd)
        return run("fetch", *argv)
    return go


def test_fetch_gets_the_prices_too(fetch, tmp_path):
    code, out, _ = fetch(FakeEodhd(), "TEST")
    assert code == 0 and "from EODHD TEST.US: filled 2024" in out
    assert "2 this run" in out
    assert "2024,2024-12-31,25,USD" in (tmp_path / "prices/TEST.csv").read_text()


@pytest.mark.parametrize(("option", "makes_file"), [("--offline", True), ("--no-prices", False)])
def test_fetch_without_downloading_prices(fetch, tmp_path, option, makes_file):
    eodhd = FakeEodhd()
    assert fetch(eodhd, "TEST", option)[0] == 0
    assert eodhd.counter.made == 0
    assert (tmp_path / "prices/TEST.csv").exists() == makes_file


def test_fetch_succeeds_when_the_prices_do_not(fetch):
    code, out, _ = fetch(FakeEodhd(error=PriceSourceError("2 listings; pass --symbol")), "TEST")
    assert code == 0 and "no prices: 2 listings" in out and 'ifrsflow fetch "TEST" --symbol' in out
    assert "type in the share prices" in out  # the file is made to fill in


def test_fetch_stops_asking_at_the_daily_limit(fetch):
    code, out, _ = fetch(FakeEodhd(limit=2), "TEST", "TEST", "TEST")
    assert code == 0 and out.count("wrote ") == 1
    assert out.count("daily limit reached") == 1 and out.count("via edgar") == 3


def test_fetch_without_a_key_says_so_once(fetch, run, monkeypatch):
    def no_key():
        raise cli.ConfigError("EODHD_API_KEY is not set")
    monkeypatch.setattr(cli, "_eodhd", no_key)
    code, out, _ = run("fetch", "TEST", "TEST")
    assert code == 0 and out.count("EODHD_API_KEY is not set") == 1
    assert out.count("type in the share prices") == 1  # and an existing file is kept


def test_the_share_can_be_chosen_for_one_company(fetch):
    _, out, _ = fetch(FakeEodhd(), "TEST", "--symbol", "TST-B.ST")
    assert "from EODHD TST-B.ST" in out
    _, out, _ = fetch(FakeEodhd(), "TEST")
    assert "from EODHD TST-B.ST" in out  # remembered
    assert "one company at a time" in fetch(FakeEodhd(), "A", "B", "--symbol", "TST-B.ST")[0]


def test_excel_gets_prices_only_when_it_downloads(fetch, run):
    eodhd = FakeEodhd()
    fetch(eodhd, "TEST", "--no-prices")
    run("excel", "TEST")
    assert eodhd.counter.made == 0
    code, out, _ = run("excel", "TEST", "--refresh")
    assert code == 0 and eodhd.counter.made == 2 and "saved" in out


def test_help_and_no_command_show_the_list(run):
    code, out, _ = run("help")
    assert code == 0
    for command in ("fetch", "excel", "show", "update-tickers", "help"):
        assert re.search(rf"^ +{command}\s", out, re.MULTILINE), command
    assert run() == run("--help") == (0, out, "")


def site_down(company, con, offline):
    request = requests.Request("GET", "https://filings.xbrl.org/api").prepare()
    raise requests.ConnectionError("HTTPSConnectionPool(...)", request=request)


def test_fetch_uses_stored_figures_when_the_site_is_down(fetch, monkeypatch):
    monkeypatch.setattr(cli, "ingest", site_down)
    code, out, err = fetch(FakeEodhd(), "TEST")
    assert code == 0 and "from EODHD TEST.US: filled 2024" in out
    assert "could not reach filings.xbrl.org" in err and "stored earlier" in err


def test_a_new_company_needs_the_site(fetch, monkeypatch):
    monkeypatch.setattr(cli, "ingest", site_down)
    monkeypatch.setattr(cli, "find_company", lambda query, offline: Company("cik:2", "New"))
    code, out, err = fetch(FakeEodhd(), "New")
    assert code == 1 and "error: New: could not reach" in err and "wrote" not in out


@pytest.mark.parametrize(("status", "down"), [(503, True), (404, False)])
def test_server_errors_count_as_down(status, down):
    response = requests.Response()
    response.status_code = status
    assert cli._is_down(requests.HTTPError(response=response)) == down
