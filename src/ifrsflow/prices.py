from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import requests

from ifrsflow.company_data import load_company
from ifrsflow.http import (
    GENERIC_USER_AGENT,
    ConfigError,
    HttpClient,
    default_client,
    load_env,
)
from ifrsflow.models import Company
from ifrsflow.pricefile import (
    major_currency,
    parse_date,
    read_price_rows,
    write_price_rows,
)
from ifrsflow.progress import waiting

EODHD_API = "https://eodhd.com/api"
OPENFIGI_SEARCH = "https://api.openfigi.com/v3/search"
RAW_DIR = Path("data/raw/eodhd")
DAILY_LIMIT = 20  # EODHD free plan
SOURCE_PREFIX = "EODHD"
MAX_GAP_DAYS = 7  # from the fiscal year end back to the last trading day
FOREIGN_FORMS = ("20-F", "40-F")  # annual reports of foreign companies at the SEC


@dataclass(frozen=True)
class Exchange:
    figi: str   # OpenFIGI's code
    eodhd: str  # EODHD's code
    currency: str
    # How EODHD writes a share class that OpenFIGI writes as NOVOB: "as_is", "hyphen" (NOVO-B), or
    # None if that was not checked
    share_class: str | None


# Home exchanges by country, checked at both services with KONE (KNEBV.HE), Volvo (VOLV-B.ST), Novo
# Nordisk and Carlsberg (NOVO-B.CO, CARL-B.CO) and Equinor (EQNR.OL). Others need --symbol.
HOME_EXCHANGES = {
    "FI": Exchange("FH", "HE", "EUR", "as_is"),
    "SE": Exchange("SS", "ST", "SEK", "hyphen"),
    "DK": Exchange("DC", "CO", "DKK", "hyphen"),
    "NO": Exchange("NO", "OL", "NOK", None),
}
EXCHANGE_CURRENCY = {"US": "USD", **{x.eodhd: x.currency for x in HOME_EXCHANGES.values()}}
MINOR_UNIT_EXCHANGES = {"LSE": "GBX", "JSE": "ZAC", "TA": "ILA"}  # quoted in hundredths
SHARE_CLASS = re.compile(r"-([A-Z])(?: SHS)?$")  # OpenFIGI names: "VOLVO AB-B SHS"


class PriceSourceError(RuntimeError):
    pass


class DailyLimitReached(PriceSourceError):
    pass


def api_key() -> str:
    load_env()
    key = os.environ.get("EODHD_API_KEY", "").strip()
    if not key:
        raise ConfigError(
            "EODHD_API_KEY is not set. Get a free key at https://eodhd.com (personal use "
            "only, 20 calls a day) and add EODHD_API_KEY=... to .env, or enter the prices "
            "in the prices file by hand.")
    return key


def daily_limit() -> int:
    load_env()
    value = os.environ.get("EODHD_DAILY_LIMIT", "").strip()
    if value and not value.isdigit():
        raise ConfigError(f"EODHD_DAILY_LIMIT must be a whole number, not {value!r}")
    return int(value) if value else DAILY_LIMIT


# Calls per day (UTC, as EODHD counts them), kept in a file. The demo token has its own quota.
class CallCounter:
    def __init__(self, path: Path | None = RAW_DIR / "usage.json", limit: int = DAILY_LIMIT,
                 today: date | None = None) -> None:
        self.path, self.limit = path, limit
        self.day = (today or datetime.now(timezone.utc).date()).isoformat()
        self.made = 0  # this run
        self._usage: dict[str, dict[str, int]] = {}
        if path and path.exists():
            try:
                self._usage = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:  # damaged file: start counting again
                pass

    def used(self, label: str = "key") -> int:
        return self._usage.get(self.day, {}).get(label, 0)

    def take(self, label: str = "key") -> None:
        if label == "key" and self.used(label) >= self.limit:
            raise DailyLimitReached(
                f"EODHD daily limit reached ({self.limit} calls on {self.day}); try tomorrow")
        self._usage = {self.day: self._usage.get(self.day, {})}  # older days dropped
        self._usage[self.day][label] = self.used(label) + 1
        self.made += 1
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._usage), encoding="utf-8")


class Eodhd:
    def __init__(self, token: str, http: HttpClient | None = None,
                 counter: CallCounter | None = None, raw_dir: Path | None = RAW_DIR) -> None:
        self.token = token
        self.http = http or default_client()
        self.counter = counter or CallCounter()
        self.raw_dir = raw_dir

    def _get(self, path: str, params: dict, save_as: str) -> list:
        self.counter.take("demo" if self.token == "demo" else "key")
        # `from None` and no error text from requests, as both have the URL with the key. No
        # retries, because each one would use up another call.
        try:
            data = self.http.get_json(f"{EODHD_API}/{path}", retries=0, params={
                **params, "api_token": self.token, "fmt": "json"})
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            hint = (" (the demo token covers only a few tickers such as AAPL.US)"
                    if self.token == "demo" else "")
            raise PriceSourceError(f"EODHD {path}: HTTP {status}{hint}") from None
        except requests.RequestException as exc:
            raise PriceSourceError(
                f"EODHD {path}: no usable answer ({type(exc).__name__})") from None
        if not isinstance(data, list):
            raise PriceSourceError(f"EODHD {path}: unexpected response, not a list")
        if self.raw_dir:
            self.raw_dir.mkdir(parents=True, exist_ok=True)
            (self.raw_dir / save_as).write_text(json.dumps(data), encoding="utf-8")
        return data

    def eod(self, symbol: str, start: date, end: date) -> list[dict]:
        return self._get(f"eod/{symbol}", {"from": start.isoformat(), "to": end.isoformat()},
                         f"{symbol}_eod.json")

    def splits(self, symbol: str) -> list[dict]:
        return self._get(f"splits/{symbol}", {}, f"{symbol}_splits.json")

    def search(self, query: str) -> list[dict]:
        return self._get(f"search/{query}", {}, f"search_{query}.json")


# adjusted_close is not used: it is adjusted for later splits and dividends, so it does not match
# the per-share figures as reported
def parse_closes(rows: list[dict]) -> dict[date, float]:
    return {date.fromisoformat(row["date"]): float(row["close"]) for row in rows
            if row.get("close") is not None}


# [(date, new shares per old one)]: "4.000000/1.000000" -> 4.0
def parse_splits(rows: list[dict]) -> list[tuple[date, float]]:
    splits = []
    for row in rows:
        new, _, old = str(row["split"]).partition("/")
        splits.append((date.fromisoformat(row["date"]), float(new) / float(old or 1)))
    return sorted(splits)


# The close of the last trading day on or before `day`
def close_on(closes: dict[date, float], day: date) -> tuple[date, float] | None:
    for back in range(MAX_GAP_DAYS + 1):
        trading_day = day - timedelta(days=back)
        if trading_day in closes:
            return trading_day, closes[trading_day]
    return None


# All splits after one day until another, multiplied
def split_ratio(splits: list[tuple[date, float]], after: date, until: date) -> float:
    return math.prod((ratio for day, ratio in splits if after < day <= until), start=1.0)


def openfigi_symbol(company: Company, http: HttpClient) -> tuple[str, str]:
    home = HOME_EXCHANGES.get(company.country or "")
    if home is None:
        raise PriceSourceError(
            f"no home exchange known for country {company.country!r}; pass --symbol "
            "(EODHD format, e.g. KNEBV.HE)")
    query = {"query": company.name, "exchCode": home.figi, "securityType2": "Common Stock"}
    headers = {"Content-Type": "application/json", "User-Agent": GENERIC_USER_AGENT}
    resp = http.session.post(OPENFIGI_SEARCH, json=query, headers=headers, timeout=http.timeout)
    resp.raise_for_status()
    return pick_openfigi(resp.json(), company.name, home)


# Does not choose between share classes: the user must do that with --symbol
def pick_openfigi(payload: dict, name: str, home: Exchange) -> tuple[str, str]:
    listings = {d["ticker"]: d for d in payload.get("data", [])
                if d.get("securityType2") == "Common Stock"}
    if len(listings) != 1:
        found = ", ".join(f"{t} ({d.get('name')})" for t, d in sorted(listings.items()))
        raise PriceSourceError(f"OpenFIGI: {len(listings)} listings for {name!r}: "
                               f"{found or 'none'}; pass --symbol (EODHD format, e.g. "
                               "VOLV-B.ST)")
    ticker, listing = next(iter(listings.items()))
    share_class = SHARE_CLASS.search(listing.get("name", ""))
    if share_class and home.share_class != "as_is":
        letter = share_class[1]
        if home.share_class != "hyphen" or not ticker.endswith(letter) or len(ticker) < 2:
            raise PriceSourceError(
                f"OpenFIGI: {ticker} ({listing.get('name')}) is a share class whose EODHD "
                f"ticker on .{home.eodhd} is not verified; pass --symbol")
        ticker = f"{ticker[:-1]}-{letter}"
    return f"{ticker}.{home.eodhd}", home.currency


def pick_search(results: list[dict], isin: str) -> tuple[str, str]:
    hits = [r for r in results if r.get("ISIN") == isin]
    hits = [r for r in hits if r.get("isPrimary")] or hits
    if len(hits) != 1:
        raise PriceSourceError(f"EODHD search: {len(hits)} listings for ISIN {isin}; "
                               "pass --symbol")
    listing = hits[0]
    return f"{listing['Code']}.{listing['Exchange']}", listing.get("Currency") or ""


# (EODHD symbol, currency of the price or None). `form` is that of the latest annual report.
def find_symbol(company: Company, reporting_currency: str, eodhd: Eodhd,
                http: HttpClient, form: str = "") -> tuple[str, str | None]:
    ticker = company.ticker
    if ticker and "." in ticker:  # stored by an earlier run
        return ticker, EXCHANGE_CURRENCY.get(ticker.rsplit(".", 1)[1])
    if ticker and company.cik:
        if reporting_currency != "USD" or form.startswith(FOREIGN_FORMS):
            # one ADR can stand for several shares or a part of one, and no tag says how many
            raise PriceSourceError(
                f"{ticker} is a foreign company at the SEC: its US ticker is probably an "
                "ADR, so its price does not match the per-share figures. Pass --symbol "
                "with the home listing, or enter prices by hand")
        return f"{ticker}.US", "USD"
    if company.isin:
        return pick_search(eodhd.search(company.isin), company.isin)
    return openfigi_symbol(company, http)


def is_manual(row: dict) -> bool:
    return bool(row.get("price")) and not row.get("source", "").startswith(SOURCE_PREFIX)


def _number(value: float, delimiter: str) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text.replace(".", ",") if delimiter == ";" else text


# (symbol, currency) the file was filled from last time
def previous_listing(rows: list[dict]) -> tuple[str, str] | None:
    for row in reversed(rows):
        words = row.get("source", "").split()
        if row.get("price") and len(words) > 1 and words[0] == SOURCE_PREFIX and "." in words[1]:
            return words[1], row.get("currency", "")
    return None


@dataclass
class PriceUpdate:
    filled: list[str] = field(default_factory=list)
    kept_manual: list[str] = field(default_factory=list)
    blank: dict[str, str] = field(default_factory=dict)  # key -> reason
    needs_fx: list[str] = field(default_factory=list)


# `reports` has the filing date of each annual report, `newest_report` that of a later interim one.
# Prices in a minor unit such as pence are written in the major one.
def merge_prices(existing: list[dict], year_ends: dict[int, date], reports: dict[int, date],
                 closes: dict[date, float], splits: list[tuple[date, float]], currency: str,
                 reporting_currency: str, symbol: str, today: date, delimiter: str = ",",
                 newest_report: date | None = None) -> tuple[list[dict], PriceUpdate]:
    currency, divisor = major_currency(currency)
    old = {row.get("fiscal_year", "").lower(): row for row in existing}
    update = PriceUpdate()
    rows = []
    source = f"{SOURCE_PREFIX} {symbol} close as traded, fetched {today.isoformat()}"

    def new_row(key: str, year_end: str, price: float | None = None, day: date | None = None,
                split: float | None = None) -> dict:
        before, found = old.get(key, {}), price is not None
        # an exchange rate belongs to one price date and currency
        same_price = (parse_date(before.get("retrieved", "")) == day
                      and before.get("currency") == currency)
        fx_rate = before.get("fx_rate", "") if same_price or not before.get("price") else ""
        if currency == reporting_currency:
            fx_rate = ""
        elif found and not fx_rate:
            update.needs_fx.append(key)
        return {**before, "fiscal_year": key, "fiscal_year_end": year_end,
                "price": _number(price / divisor, delimiter) if found else "",
                "currency": currency if found else reporting_currency,
                "source": source if found else "",
                "retrieved": day.isoformat() if day else "", "fx_rate": fx_rate,
                "split_since_report": _number(split, delimiter) if split else "",
                "shares_per_adr": before.get("shares_per_adr", "") if symbol.endswith(".US") else ""}

    for fy, end in sorted(year_ends.items()):
        key = str(fy)
        before = old.get(key)
        if before and is_manual(before):
            rows.append({**before, "fiscal_year_end": end.isoformat()})
            update.kept_manual.append(key)
            continue
        hit = close_on(closes, end)
        filed = reports.get(fy)
        ratio = split_ratio(splits, end, filed) if filed else 1.0
        if hit and ratio != 1:
            update.blank[key] = (
                f"the shares were split {ratio:g} for 1 between the year end and the annual report "
                f"({filed}), whose figures are per new share; type in the year-end price divided "
                f"by {ratio:g}")
            hit = None
        if hit:
            day, close = hit
            rows.append(new_row(key, end.isoformat(), close, day))
            update.filled.append(key)
        elif before and before.get("price") and key not in update.blank:
            rows.append(before)  # an earlier EODHD close, outside today's history
        else:
            update.blank.setdefault(key, "no close returned for the year end")
            rows.append(new_row(key, end.isoformat()))
    rows += [row for key, row in old.items() if key != "latest" and key not in map(str, year_ends)]
    rows.sort(key=lambda row: int(row["fiscal_year"]))

    before = old.get("latest")
    if before and is_manual(before):
        latest = before
        update.kept_manual.append("latest")
    elif closes:
        day = max(closes)
        since = newest_report or (reports[max(reports)] if reports else None)
        ratio = split_ratio(splits, since, day) if since else 1.0
        latest = new_row("latest", "", closes[day], day, ratio if ratio != 1 else None)
        update.filled.append("latest")
    else:
        latest = before or new_row("latest", "")
        update.blank["latest"] = "no close returned"
    return [*rows, latest], update


# The first filing of each fiscal year
def report_dates(con: duckdb.DuckDBPyConnection, company_id: str) -> dict[int, date]:
    return dict(con.execute(
        "SELECT fiscal_year, min(filed_date) FROM filings WHERE company_id = ? "
        "GROUP BY fiscal_year", [company_id]).fetchall())


def latest_form(con: duckdb.DuckDBPyConnection, company_id: str) -> str:
    row = con.execute("SELECT form FROM filings WHERE company_id = ? "
                      "ORDER BY filed_date DESC LIMIT 1", [company_id]).fetchone()
    return (row[0] if row else None) or ""


# (EODHD symbol, currency): the one given, else the one used last time, else looked up
def resolve_symbol(company: Company, reporting_currency: str, eodhd: Eodhd,
                   http: HttpClient | None = None, symbol: str | None = None,
                   currency: str | None = None, form: str = "",
                   previous: tuple[str, str] | None = None) -> tuple[str, str]:
    if symbol:
        symbol, found = symbol.upper(), None
        if "." not in symbol:
            raise PriceSourceError("--symbol must be in EODHD format, e.g. KNEBV.HE or AAPL.US")
        if previous and previous[0] == symbol:
            found = previous[1]
        found = found or EXCHANGE_CURRENCY.get(symbol.rsplit(".", 1)[1])
    elif previous:
        symbol, found = previous
    else:
        symbol, found = find_symbol(company, reporting_currency, eodhd,
                                    http or default_client(), form)
    if not (currency or found):
        raise PriceSourceError(f"trading currency of {symbol} unknown; pass --currency "
                               "(GBX if a London price is in pence)")
    minor = MINOR_UNIT_EXCHANGES.get(symbol.rsplit(".", 1)[1])
    if minor and not currency and found == major_currency(minor)[0]:
        # the file has the converted price, so it does not tell how the exchange quotes
        raise PriceSourceError(f"pass --currency {minor} or {found} for {symbol}: most shares "
                               f"there are quoted in hundredths ({minor})")
    return symbol, currency or found


def update_prices(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                  eodhd: Eodhd, symbol: str, currency: str, years: int = 10,
                  today: date | None = None) -> PriceUpdate:
    today = today or date.today()
    data = load_company(con, company.company_id, years)
    year_ends = {fy: data.year_end[fy] for fy in data.years}
    start = min(year_ends.values()) - timedelta(days=MAX_GAP_DAYS)
    existing, delimiter = read_price_rows(path) if path.exists() else ([], ",")
    with waiting(f"downloading prices of {symbol} from EODHD"):
        closes = parse_closes(eodhd.eod(symbol, start, today))
        splits = parse_splits(eodhd.splits(symbol))
    rows, update = merge_prices(existing, year_ends, report_dates(con, company.company_id),
                                closes, splits, currency, data.currency, symbol, today, delimiter,
                                newest_report=data.newest_filed if data.ltm else None)
    write_price_rows(path, rows, delimiter)
    return update
