"""`ifrsflow prices`: parsing EODHD responses, split handling, and prices entered by hand.

The EODHD responses in tests/fixtures/eodhd/ were recorded from the API with its
documented `demo` token (AAPL.US, 2026-12-15). EODHD's terms forbid redistributing
its data, so that folder is git-ignored and these tests skip where it is missing; to
record it again: EODHD_API_KEY=demo ifrsflow prices AAPL, then copy
data/raw/eodhd/AAPL.US_*.json there.

Expected values come from outside the API:
* Apple's 4-for-1 split: "trading will begin on a split-adjusted basis on August 31,
  2020" (apple.com/newsroom/2020/07/apple-reports-third-quarter-results/).
* AAPL close on 2026-12-14: 332.67 (stockanalysis.com/stocks/aapl/history).
* EODHD's adjusted_close equals StatMuse's (dividend- and split-adjusted) closes,
  52.46 on 2019-09-27 and 108.73 on 2020-09-25, so the as-traded `close` is the one
  that differs from them.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from ifrsflow.http import ConfigError
from ifrsflow.models import Company
from ifrsflow.prices import (
    HOME_EXCHANGES,
    CallCounter,
    PriceSourceError,
    api_key,
    close_on,
    find_symbol,
    merge_prices,
    parse_closes,
    parse_splits,
    pick_openfigi,
    read_price_file,
    write_price_file,
)

FIXTURES = Path(__file__).parent / "fixtures"
EODHD = FIXTURES / "eodhd"
needs_eodhd = pytest.mark.skipif(not (EODHD / "AAPL.US_eod.json").exists(),
                                 reason="recorded EODHD responses are not in the repo "
                                        "(EODHD terms); see the module docstring")

# Apple fiscal year ends (last Saturday of September) and 10-K filing dates (EDGAR)
AAPL_YEAR_ENDS = {2019: date(2019, 9, 28), 2020: date(2020, 9, 26),
                  2025: date(2025, 9, 27), 2026: date(2026, 9, 26)}
AAPL_10K_FILED = {2019: date(2019, 10, 31), 2020: date(2020, 10, 30),
                  2025: date(2025, 10, 31), 2026: date(2026, 10, 30)}


def load(name):
    return json.loads((EODHD / name).read_text())


@pytest.fixture
def aapl():
    return parse_closes(load("AAPL.US_eod.json")), parse_splits(load("AAPL.US_splits.json"))


def merge(closes, splits, existing=(), year_ends=AAPL_YEAR_ENDS, reports=AAPL_10K_FILED,
          **kw):
    rows, upd = merge_prices(list(existing), year_ends, reports, closes, splits, "USD", "USD",
                             "AAPL.US", date(2026, 12, 15), **kw)
    return {r["fiscal_year"]: r for r in rows}, upd


@needs_eodhd
def test_close_is_as_traded_not_adjusted(aapl):
    closes, _ = aapl
    raw = {r["date"]: r for r in load("AAPL.US_eod.json")}
    assert raw["2019-09-27"]["adjusted_close"] == pytest.approx(52.46, abs=0.005)  # StatMuse
    assert closes[date(2019, 9, 27)] == raw["2019-09-27"]["close"] == 218.82
    assert closes[date(2026, 12, 14)] == 332.67  # stockanalysis.com


@needs_eodhd
def test_splits_parsed(aapl):
    _, splits = aapl
    assert (date(2020, 8, 31), 4.0) in splits  # Apple newsroom
    assert (date(2014, 6, 9), 7.0) in splits


@needs_eodhd
def test_year_end_on_a_saturday_uses_the_friday_close(aapl):
    closes, _ = aapl
    assert close_on(closes, date(2025, 9, 27)) == (date(2025, 9, 26), closes[date(2025, 9, 26)])
    assert close_on(closes, date(2016, 9, 24)) is None  # before the recorded history


@needs_eodhd
def test_fiscal_years_get_the_price_as_traded_then(aapl):
    rows, upd = merge(*aapl)
    # FY2019 before the 4:1 split, FY2020 after it: each matches its own 10-K's EPS
    assert float(rows["2019"]["price"]) == 218.82
    assert float(rows["2020"]["price"]) == 112.28
    assert rows["2019"]["retrieved"] == "2019-09-27"
    assert rows["2019"]["source"].startswith("EODHD AAPL.US")
    assert float(rows["latest"]["price"]) == 332.67
    assert rows["latest"]["split_since_report"] == ""  # no split since the FY2026 10-K
    assert upd.blank == {}


@needs_eodhd
def test_split_after_the_last_report_goes_on_the_latest_row(aapl):
    closes, splits = aapl
    # as run on 2020-09-25, when the FY2019 10-K was the latest report
    closes = {d: c for d, c in closes.items() if d <= date(2020, 9, 25)}
    rows, _ = merge(closes, splits, year_ends={2019: AAPL_YEAR_ENDS[2019]},
                    reports={2019: AAPL_10K_FILED[2019]})
    assert float(rows["latest"]["price"]) == 112.28
    assert float(rows["latest"]["split_since_report"]) == 4


@needs_eodhd
def test_split_between_year_end_and_report_leaves_the_year_blank(aapl):
    # a hypothetical fiscal year ending 2020-08-28, reported after the split
    rows, upd = merge(*aapl, year_ends={2020: date(2020, 8, 28)},
                      reports={2020: date(2020, 10, 30)})
    assert rows["2020"]["price"] == ""
    assert "split" in upd.blank["2020"]


@needs_eodhd
def test_years_outside_the_history_stay_blank(aapl):
    closes, splits = aapl
    # the free plan returns about one year of history
    closes = {d: c for d, c in closes.items() if d >= date(2025, 12, 15)}
    rows, upd = merge(closes, splits)
    assert rows["2019"]["price"] == rows["2025"]["price"] == ""
    assert float(rows["2026"]["price"]) == closes[date(2026, 9, 25)]
    assert set(upd.blank) == {"2019", "2020", "2025"}


@needs_eodhd
def test_prices_entered_by_hand_are_kept(aapl, tmp_path):
    path = tmp_path / "AAPL.csv"
    # a semicolon file with decimal commas, as Excel saves it in a Finnish locale
    path.write_text("sep=;\nfiscal_year;fiscal_year_end;price;currency;source;retrieved\n"
                    "2025;2025-09-27;250,00;USD;my broker;2025-09-26\n"
                    "2020;2020-09-26;;USD;;\n"
                    "latest;;300,5;USD;Nasdaq;2026-12-01\n")
    existing, delimiter = read_price_file(path)
    rows, upd = merge(*aapl, existing=existing, delimiter=delimiter)
    write_price_file(path, list(rows.values()), delimiter)
    again, _ = read_price_file(path)
    by_year = {r["fiscal_year"]: r for r in again}
    assert by_year["2025"]["price"] == "250,00" and by_year["2025"]["source"] == "my broker"
    assert by_year["latest"]["price"] == "300,5" and by_year["latest"]["source"] == "Nasdaq"
    assert by_year["2020"]["price"] == "112,28"  # the empty row is filled
    assert sorted(upd.kept_manual) == ["2025", "latest"]
    assert path.read_text().startswith("sep=;")


@needs_eodhd
def test_earlier_eodhd_rows_are_refreshed_or_kept(aapl):
    closes, splits = aapl
    earlier = [{"fiscal_year": "2019", "price": "218.82", "currency": "USD",
                "source": "EODHD AAPL.US close as traded, fetched 2026-01-02",
                "retrieved": "2019-09-27"}]
    recent = {d: c for d, c in closes.items() if d >= date(2025, 12, 15)}
    rows, upd = merge(recent, splits, existing=earlier)
    assert rows["2019"]["price"] == "218.82"  # outside today's history, not erased
    assert "2019" not in upd.blank


def figi(name):
    # recorded POST https://api.openfigi.com/v3/search with
    # {"query": <company name>, "exchCode": <exchange>, "securityType2": "Common Stock"}
    return json.loads((FIXTURES / f"openfigi_search_{name}.json").read_text())


# EODHD symbols checked on eodhd.com/exchange/{CO,ST,OL} and for KONE given by the user
@pytest.mark.parametrize("fixture,name,country,expected", [
    ("kone_fh", "KONE OYJ", "FI", ("KNEBV.HE", "EUR")),
    ("novo_dc", "NOVO NORDISK A/S", "DK", ("NOVO-B.CO", "DKK")),  # NOVOB on OpenFIGI
    ("equinor_no", "EQUINOR ASA", "NO", ("EQNR.OL", "NOK")),
])
def test_openfigi_listing_to_eodhd_symbol(fixture, name, country, expected):
    assert pick_openfigi(figi(fixture), name, HOME_EXCHANGES[country]) == expected


@pytest.mark.parametrize("fixture,name,country", [
    ("volvo_ss", "VOLVO AB", "SE"),        # VOLVB, VOLVA and Volvo Car's VOLCARB
    ("carlsberg_dc", "CARLSBERG AS", "DK"),  # CARLB and CARLA
])
def test_several_share_classes_need_symbol(fixture, name, country):
    with pytest.raises(PriceSourceError, match="--symbol"):
        pick_openfigi(figi(fixture), name, HOME_EXCHANGES[country])


def test_share_class_on_an_unverified_exchange_needs_symbol():
    # Oslo: no share-class listing was checked, so NOVOB's form is not assumed there
    novo_on_oslo = {"data": [{**figi("novo_dc")["data"][0], "exchCode": "NO"}]}
    with pytest.raises(PriceSourceError, match="not verified"):
        pick_openfigi(novo_on_oslo, "NOVO NORDISK A/S", HOME_EXCHANGES["NO"])


def test_symbol_for_us_filers():
    aapl = Company(company_id="cik:0000320193", name="Apple Inc.", ticker="AAPL",
                   cik="0000320193")
    assert find_symbol(aapl, "USD", eodhd=None, http=None) == ("AAPL.US", "USD")
    novo = Company(company_id="cik:0000353278", name="NOVO NORDISK A S", ticker="NVO",
                   cik="0000353278")
    with pytest.raises(PriceSourceError, match="ADR"):
        find_symbol(novo, "DKK", eodhd=None, http=None)
    stored = Company(company_id="lei:x", name="KONE OYJ", ticker="KNEBV.HE")
    assert find_symbol(stored, "EUR", eodhd=None, http=None) == ("KNEBV.HE", "EUR")


def test_daily_call_limit(tmp_path):
    counter = CallCounter(tmp_path / "usage.json", limit=2, today=date(2026, 12, 15))
    counter.take()
    counter.take()
    with pytest.raises(PriceSourceError, match="daily limit"):
        counter.take()
    counter.take("demo")  # the demo token has its own quota
    again = CallCounter(tmp_path / "usage.json", limit=2, today=date(2026, 12, 15))
    assert again.used() == 2
    assert CallCounter(tmp_path / "usage.json", today=date(2026, 12, 16)).used() == 0


def test_missing_key_message(monkeypatch, tmp_path):
    monkeypatch.setattr("ifrsflow.prices.load_dotenv", lambda: None)  # ignore a real .env
    monkeypatch.delenv("EODHD_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="EODHD_API_KEY"):
        api_key()
