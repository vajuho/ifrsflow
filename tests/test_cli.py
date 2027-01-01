from __future__ import annotations

import re
from collections import Counter
from datetime import date
from types import SimpleNamespace

import pytest
import requests

from ifrsflow import cli
from ifrsflow.http import SlowServerError
from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
from ifrsflow.pipeline import IngestResult
from ifrsflow.prices import CallCounter, Eodhd, PriceSourceError
from ifrsflow.storage import init_db, note_update, upsert_company, upsert_rows


# Runs a command in an empty folder where Test Corp is already stored
@pytest.fixture
def run(tmp_path, monkeypatch, capsys, edgar_payload):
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


def test_a_slow_site_is_not_called_unreachable(run, monkeypatch):
    def lookup(query, offline):
        raise SlowServerError("filings.xbrl.org is very slow or overloaded: no answer in 180 seconds")

    monkeypatch.setattr(cli, "find_company", lookup)
    assert "error: KONE: filings.xbrl.org is very slow" in run("fetch", "KONE")[2]


# Counts calls like the real one, without the internet
class FakeEodhd(Eodhd):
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


def test_excel_downloads_once_a_day(fetch, run):
    eodhd = FakeEodhd()
    fetch(eodhd, "TEST", "--no-prices")
    run("excel", "TEST", "--offline")
    assert eodhd.counter.made == 0
    with init_db() as con:
        note_update(con, "cik:1", "reports", date.today())
    code, out, _ = run("excel", "TEST")  # the reports are from today, the prices are not
    assert code == 0 and eodhd.counter.made == 2 and "saved" in out
    run("excel", "TEST")
    assert eodhd.counter.made == 2
    run("excel", "TEST", "--refresh")
    assert eodhd.counter.made == 4


# Runs `excel` as if the reports had been downloaded on the given day
@pytest.fixture
def excel(run, monkeypatch):
    eodhd = FakeEodhd()
    monkeypatch.setattr(cli, "_eodhd", lambda: eodhd)
    with init_db() as con:
        note_update(con, "cik:1", "reports", date.today())

    def go(*argv):
        assert run("excel", "TEST", *argv)[0] == 0
        return eodhd.counter.made
    return go


def test_a_workbook_of_one_year_does_not_leave_the_other_prices_out(excel, tmp_path):
    assert excel("--years", "1") == 2
    text = (tmp_path / "prices/TEST.csv").read_text()
    assert "2023,2023-12-31" in text and "2024,2024-12-31,25" in text
    assert excel() == 2  # everything is there already
    assert excel("--years", "15") == 2  # there are only two years


def test_prices_are_downloaded_again_when_years_are_missing(excel, tmp_path):
    excel()
    path = tmp_path / "prices/TEST.csv"
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                            if not line.startswith("2023")))
    assert excel() == 4 and "2023,2023-12-31" in path.read_text()
    assert excel() == 4  # 2023 has no price, but it has been tried


def test_a_deleted_prices_file_is_downloaded_again(excel, tmp_path):
    excel()
    path = tmp_path / "prices/TEST.csv"
    path.unlink()
    assert excel() == 4 and "2024,2024-12-31,25" in path.read_text()
    path.unlink()
    assert excel("--offline") == 4 and "25" not in path.read_text()  # an empty file to fill in
    assert excel() == 6 and "2024,2024-12-31,25" in path.read_text()


def test_excel_tries_the_prices_again_when_they_failed(fetch, run, monkeypatch):
    out = fetch(FakeEodhd(limit=0), "TEST")[1]
    assert "daily limit reached" in out
    working = FakeEodhd()
    monkeypatch.setattr(cli, "_eodhd", lambda: working)
    assert "filled" in run("excel", "TEST")[1] and working.counter.made == 2


def test_excel_says_when_the_figures_could_not_be_updated(run, monkeypatch):
    def refuse(company, con, offline):
        raise cli.ConfigError("SEC_USER_AGENT is not set")
    monkeypatch.setattr(cli, "ingest", refuse)
    code, out, err = run("excel", "TEST")
    assert code == 0 and "saved" in out
    assert "NOT updated: SEC_USER_AGENT is not set" in err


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


def test_the_output_is_an_excel_file(run, tmp_path):
    code, _, err = run("excel", "TEST", "--offline", "--out", "ko.pdf")
    assert code == 2 and "'ko.pdf' must end in .xlsx" in err
    assert run("excel", "TEST", "--offline", "--out", "ko")[0] == 0
    assert (tmp_path / "ko.xlsx").exists()
    assert "'abc' is not a number of years like 10" in run("excel", "TEST", "--years", "abc")[2]


def test_failed_checks_are_explained(capsys):
    result = IngestResult(Company("cik:1", "Test", ticker="T"), "edgar", filings=2, rows=3,
                          checks=Counter({"pass": 5, "fail": 1}),
                          failures=[{"check_name": "has_revenue", "filing_id": "a",
                                     "period_end": "2024-12-31", "detail": None}])
    cli._print_result(result, 0)
    out = capsys.readouterr().out
    assert "checks: 5 passed, 1 found a missing or inconsistent figure\n" in out and "The workbook is still made." in out
    assert 'ifrsflow fetch "T" --offline --no-prices --show-failures 1' in out
    cli._print_result(result, 5)
    assert "To list what was found" not in capsys.readouterr().out


def test_the_exchange_rate_is_explained_with_the_new_prices_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "write_price_template", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "note_update", lambda *args: None)
    monkeypatch.setattr(cli, "load_company", lambda *args: SimpleNamespace(
        currency="EUR", may_have_adrs=True))
    cli._write_template(None, Company("cik:2", "ASML", cik="2"), tmp_path / "ASML.csv", 10)
    out = capsys.readouterr().out
    assert "fx_rate, 1 USD in EUR" in out and "shares_per_adr, 5 for TSMC" in out
