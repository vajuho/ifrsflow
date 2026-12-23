import pytest
import requests

from ifrsflow import cli
from ifrsflow.models import Company
from ifrsflow.normalize import normalize_edgar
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


def test_the_eodhd_key_is_asked_for_before_any_download(run, monkeypatch):
    monkeypatch.setattr("ifrsflow.prices.load_env", lambda: None)
    monkeypatch.delenv("EODHD_API_KEY", raising=False)
    monkeypatch.setattr(cli, "find_company", lambda *a: pytest.fail("looked up first"))
    assert "EODHD_API_KEY is not set" in run("prices", "Another")[0]
