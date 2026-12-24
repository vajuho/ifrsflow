"""Prices from EODHD and the prices file. All prices and listings here are invented."""
from __future__ import annotations

from datetime import date

import pytest
import requests

from ifrsflow.http import ConfigError
from ifrsflow.models import Company
from ifrsflow.pricefile import (
    PriceFileError,
    load_prices,
    major_currency,
    read_price_rows,
    write_price_rows,
)
from ifrsflow.prices import (
    HOME_EXCHANGES,
    CallCounter,
    Eodhd,
    PriceSourceError,
    api_key,
    close_on,
    daily_limit,
    find_symbol,
    merge_prices,
    parse_closes,
    parse_splits,
    pick_openfigi,
    pick_search,
    previous_listing,
    resolve_symbol,
)

# A company with fiscal years ending on a Saturday and a 4-for-1 split on 2020-08-31
YEAR_ENDS = {2019: date(2019, 9, 28), 2020: date(2020, 9, 26), 2025: date(2025, 9, 27)}
REPORTS = {2019: date(2019, 10, 31), 2020: date(2020, 10, 30), 2025: date(2025, 10, 31)}
CLOSES = parse_closes([
    {"date": "2019-09-26", "close": 399.0, "adjusted_close": 98.0},
    {"date": "2019-09-27", "close": 400.0, "adjusted_close": 98.3},
    {"date": "2020-08-28", "close": 480.0, "adjusted_close": 118.0},
    {"date": "2020-09-25", "close": 110.0, "adjusted_close": 108.0},
    {"date": "2025-09-26", "close": 250.0, "adjusted_close": 250.0},
    {"date": "2025-12-12", "close": 300.0, "adjusted_close": 300.0},
    {"date": "2025-12-15", "close": None, "adjusted_close": None},
])
SPLITS = parse_splits([{"date": "2020-08-31", "split": "4.000000/1.000000"}])


def merge(closes=CLOSES, splits=SPLITS, existing=(), year_ends=YEAR_ENDS, reports=REPORTS,
          currency="USD", **kw):
    rows, upd = merge_prices(list(existing), year_ends, reports, closes, splits, currency, "USD",
                             "TEST.US", date(2025, 12, 15), **kw)
    return {r["fiscal_year"]: r for r in rows}, upd


def eodhd_row(year="2019", price="400", retrieved="2019-09-27", **kw):
    return {"fiscal_year": year, "price": price, "currency": "USD", "retrieved": retrieved,
            "source": "EODHD TEST.US close as traded, fetched 2025-01-02", **kw}


def test_close_is_as_traded_not_adjusted():
    assert CLOSES[date(2019, 9, 27)] == 400.0
    assert date(2025, 12, 15) not in CLOSES
    assert SPLITS == [(date(2020, 8, 31), 4.0)]


def test_year_end_on_a_saturday_uses_the_friday_close():
    assert close_on(CLOSES, date(2019, 9, 28)) == (date(2019, 9, 27), 400.0)
    assert close_on(CLOSES, date(2016, 9, 24)) is None


def test_fiscal_years_get_the_price_as_traded_then():
    rows, upd = merge()
    assert [rows[k]["price"] for k in ("2019", "2020", "2025", "latest")] == [
        "400", "110", "250", "300"]
    assert rows["2019"]["retrieved"] == "2019-09-27"
    assert rows["2019"]["source"].startswith("EODHD TEST.US")
    assert rows["latest"]["split_since_report"] == ""
    assert upd.blank == {}


def test_split_after_the_last_report_goes_on_the_latest_row():
    closes = {d: c for d, c in CLOSES.items() if d <= date(2020, 9, 25)}
    rows, _ = merge(closes, year_ends={2019: YEAR_ENDS[2019]}, reports={2019: REPORTS[2019]})
    assert (rows["latest"]["price"], rows["latest"]["split_since_report"]) == ("110", "4")


def test_split_between_year_end_and_report_leaves_the_year_blank():
    # also when an earlier run had filled it
    rows, upd = merge(year_ends={2020: date(2020, 8, 28)}, reports={2020: REPORTS[2020]},
                      existing=[eodhd_row("2020", "480", "2020-08-28")])
    assert rows["2020"]["price"] == ""
    assert "divided by 4" in upd.blank["2020"]


def test_years_outside_the_history_stay_blank_or_keep_the_earlier_close():
    recent = {d: c for d, c in CLOSES.items() if d >= date(2025, 1, 1)}
    rows, upd = merge(recent, existing=[eodhd_row()])
    assert rows["2019"]["price"] == "400"  # filled by an earlier run
    assert rows["2020"]["price"] == "" and set(upd.blank) == {"2020"}


FINNISH = ("fiscal_year;fiscal_year_end;price;currency;source;retrieved;my notes\n"
           "2015;26.9.2015;99,50;USD;välittäjä;25.9.2015;ostin\n"
           "2025;27.9.2025;1\u00a0250,00;USD;välittäjä;26.9.2025;\n"
           "2020;26.9.2020;;USD;;;\n"
           ";;;;;;\n"
           "latest;;300,5;USD;Nasdaq;1.12.2025;\n")


def test_a_file_saved_by_finnish_excel(tmp_path):
    path = tmp_path / "p.csv"
    path.write_bytes(FINNISH.encode("cp1252"))
    prices = load_prices(path)
    assert prices["2025"]["price"] == 1250.0
    assert prices["2025"]["retrieved"] == date(2025, 9, 26)
    assert prices["2025"]["source"] == "välittäjä"
    assert prices["latest"]["price"] == 300.5 and prices["2020"]["price"] is None


def test_prices_entered_by_hand_are_kept(tmp_path):
    path = tmp_path / "p.csv"
    path.write_bytes(FINNISH.encode("cp1252"))
    existing, delimiter = read_price_rows(path)
    rows, upd = merge(existing=existing, delimiter=delimiter)
    write_price_rows(path, list(rows.values()), delimiter)
    again = {r["fiscal_year"]: r for r in read_price_rows(path)[0]}
    assert again["2025"]["price"] == "1\u00a0250,00" and again["2025"]["source"] == "välittäjä"
    assert again["latest"]["price"] == "300,5"
    # a year outside the export and a column of the user's own survive too
    assert again["2015"]["price"] == "99,50" and again["2015"]["my notes"] == "ostin"
    assert again["2020"]["price"] == "110"  # the empty row is filled
    assert sorted(upd.kept_manual) == ["2025", "latest"]
    assert list(rows) == ["2015", "2019", "2020", "2025", "latest"]
    assert path.read_bytes().startswith(b"sep=;\r\n") and b"\r\r\n" not in path.read_bytes()


def test_exchange_rate_is_dropped_with_the_price_it_belongs_to():
    old = [eodhd_row(currency="SEK", fx_rate="0.10"),
           eodhd_row("latest", "290", "2025-12-01", currency="SEK", fx_rate="0.11")]
    rows, upd = merge(existing=old, currency="SEK")
    assert rows["2019"]["fx_rate"] == "0.10"   # same day and currency
    assert rows["latest"]["fx_rate"] == ""     # a new day
    assert upd.needs_fx == ["2020", "2025", "latest"]
    # Excel with Finnish settings rewrites the date; it is still the same day
    rows, _ = merge(existing=[eodhd_row(currency="SEK", fx_rate="0,85", retrieved="27.9.2019")],
                    currency="SEK")
    assert rows["2019"]["fx_rate"] == "0,85"


def test_pence_are_converted_to_pounds(tmp_path):
    assert major_currency("GBp") == major_currency("gbx") == ("GBP", 100)
    assert major_currency("gbp") == ("GBP", 1)
    rows, _ = merge(currency="GBX")
    assert (rows["2019"]["price"], rows["2019"]["currency"]) == ("4", "GBP")
    path = tmp_path / "p.csv"
    path.write_text("fiscal_year,price,currency\n2024,2550,GBp\n")
    assert load_prices(path)["2024"]["price"] == 25.5
    assert load_prices(path)["2024"]["currency"] == "GBP"


def test_text_without_a_column_heading_is_kept(tmp_path):
    path = tmp_path / "p.csv"
    path.write_text("fiscal_year,price,,currency\n2015,5,my note,USD,and more\n")
    rows, _ = merge(existing=read_price_rows(path)[0])
    write_price_rows(path, list(rows.values()))
    assert "my note" in path.read_text() and "and more" in path.read_text()


def test_the_same_year_twice_is_refused(tmp_path):
    path = tmp_path / "p.csv"
    path.write_text("fiscal_year,price\n2024,1\n2024,2\n")
    with pytest.raises(PriceFileError, match="line 3: 2024 is in the file twice"):
        load_prices(path)


def listings(*pairs, exch="FH"):
    return {"data": [{"ticker": t, "name": n, "exchCode": exch, "securityType2": "Common Stock"}
                     for t, n in pairs]}


@pytest.mark.parametrize("ticker,name,country,expected", [
    ("AAAV", "AAA OYJ-B", "FI", ("AAAV.HE", "EUR")),
    ("BBBB", "BBB A/S-B", "DK", ("BBB-B.CO", "DKK")),
    ("CCC", "CCC ASA", "NO", ("CCC.OL", "NOK")),
])
def test_openfigi_listing_to_eodhd_symbol(ticker, name, country, expected):
    assert pick_openfigi(listings((ticker, name)), name, HOME_EXCHANGES[country]) == expected


def test_unclear_listings_need_symbol():
    two = listings(("DDDB", "DDD AB-B SHS"), ("DDDA", "DDD AB-A SHS"))
    with pytest.raises(PriceSourceError, match="--symbol"):
        pick_openfigi(two, "DDD AB", HOME_EXCHANGES["SE"])
    # Oslo: how EODHD writes share classes there has not been checked
    with pytest.raises(PriceSourceError, match="not verified"):
        pick_openfigi(listings(("BBBB", "BBB ASA-B")), "BBB ASA", HOME_EXCHANGES["NO"])


def test_search_by_isin_takes_the_primary_listing():
    hits = [{"Code": "EEE", "Exchange": "LSE", "ISIN": "X", "Currency": "GBX", "isPrimary": True},
            {"Code": "EEE", "Exchange": "F", "ISIN": "X", "Currency": "EUR", "isPrimary": False}]
    assert pick_search(hits, "X") == ("EEE.LSE", "GBX")


def test_symbol_for_sec_filers():
    us = Company("cik:1", "Test Inc.", ticker="TEST", cik="1")
    assert find_symbol(us, "USD", None, None, form="10-K") == ("TEST.US", "USD")
    for currency, form in (("DKK", "20-F"), ("USD", "20-F"), ("USD", "40-F/A")):
        with pytest.raises(PriceSourceError, match="ADR"):
            find_symbol(us, currency, None, None, form=form)


def test_the_listing_used_last_time_is_used_again():
    rows = [eodhd_row(currency="CHF", source="EODHD FFF.SW close as traded, fetched x")]
    assert previous_listing(rows) == ("FFF.SW", "CHF")
    assert previous_listing([{"price": "5", "source": "my broker"}]) is None
    company = Company("cik:1", "Test", ticker="TEST", cik="1")
    assert resolve_symbol(company, "CHF", None, previous=("FFF.SW", "CHF")) == ("FFF.SW", "CHF")
    with pytest.raises(PriceSourceError, match="--currency"):
        resolve_symbol(company, "CHF", None, symbol="GGG.PA")


def test_london_prices_need_an_explicit_currency():
    company = Company("lei:1", "Test plc", lei="1")
    with pytest.raises(PriceSourceError, match="GBX"):
        resolve_symbol(company, "GBP", None, symbol="HHH.LSE", previous=("HHH.LSE", "GBP"))
    with pytest.raises(PriceSourceError, match="ZAC"):
        resolve_symbol(company, "ZAR", None, previous=("III.JSE", "ZAR"))
    assert resolve_symbol(company, "GBP", None, symbol="HHH.LSE", currency="GBX") == (
        "HHH.LSE", "GBX")


@pytest.mark.parametrize("error", [
    requests.ConnectionError("Max retries: /api/eod/X?api_token=SECRET"),
    requests.HTTPError("403 for url https://eodhd.com/api/eod/X?api_token=SECRET"),
])
def test_the_api_key_is_never_in_an_error(error, tmp_path):
    class Http:
        def get_json(self, url, params=None, retries=None):
            assert retries == 0  # each retry would use up a call
            raise error

    eodhd = Eodhd("SECRET", http=Http(), counter=CallCounter(tmp_path / "usage.json"))
    with pytest.raises(PriceSourceError) as exc:
        eodhd.splits("TEST.US")
    assert "SECRET" not in str(exc.value)
    assert exc.value.__suppress_context__  # nor in the traceback
    assert eodhd.counter.made == 1


def test_daily_call_limit(tmp_path):
    path = tmp_path / "usage.json"
    counter = CallCounter(path, limit=2, today=date(2026, 12, 15))
    counter.take()
    counter.take()
    with pytest.raises(PriceSourceError, match="daily limit"):
        counter.take()
    counter.take("demo")  # the demo token has its own quota
    assert CallCounter(path, limit=2, today=date(2026, 12, 15)).used() == 2
    assert CallCounter(path, today=date(2026, 12, 16)).used() == 0
    path.write_text("{")
    assert CallCounter(path).used() == 0


def test_settings_from_the_environment(monkeypatch):
    monkeypatch.setattr("ifrsflow.prices.load_env", lambda: None)  # ignore a real .env
    monkeypatch.delenv("EODHD_API_KEY", raising=False)
    monkeypatch.delenv("EODHD_DAILY_LIMIT", raising=False)
    with pytest.raises(ConfigError, match="EODHD_API_KEY"):
        api_key()
    assert daily_limit() == 20
    monkeypatch.setenv("EODHD_DAILY_LIMIT", "100000")
    assert daily_limit() == 100_000


@pytest.mark.parametrize("price", ["-60", "0", "nan", "inf"])
def test_impossible_prices_are_refused(tmp_path, price):
    path = tmp_path / "p.csv"
    path.write_text(f"fiscal_year,price,currency\n2024,{price},USD\n")
    with pytest.raises(PriceFileError, match="line 2: price"):
        read_price_rows(path)
