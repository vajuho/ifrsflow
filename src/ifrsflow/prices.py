"""Share prices from EOD Historical Data (EODHD) for the prices file.

`ifrsflow fetch <company>` fills prices/<ticker or name>.csv with the as-traded
closing price (EODHD's `close`, not `adjusted_close`) on each fiscal year end, and
the latest close. Rules:

* A row with a price that did not come from EODHD was entered by hand and is never
  changed. Rows of other years and columns the user added are kept too.
* A year the API returns no close for stays blank; nothing is estimated.
* A fiscal year with a split between its year end and its annual report stays blank:
  the report's per-share figures are already on the post-split basis, the year-end
  close is not.
* Splits after the latest annual report go into `split_since_report` on the latest
  row, which the workbook uses to put the latest price back on the report's basis.

EODHD's terms allow personal use only, with no redistribution: the API key is read
from EODHD_API_KEY in .env, and the responses stay in data/raw/eodhd/. The free plan
allows 20 calls a day; each request counts as one call, failed ones included, so
calls are counted per day in data/raw/eodhd/usage.json and refused over the limit
(EODHD_DAILY_LIMIT in .env, for other plans).

Without an ISIN or ticker (ESEF filers), the listing is looked up on OpenFIGI
(free, no key) by company name on the home exchange.
"""
from __future__ import annotations

import json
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
# The last trading day on or before a fiscal year end must fall within this many days
# of it (weekends, holidays); otherwise the year is left blank.
MAX_GAP_DAYS = 7
FOREIGN_FORMS = ("20-F", "40-F")  # annual reports of foreign companies at the SEC


@dataclass(frozen=True)
class Exchange:
    figi: str            # OpenFIGI exchCode
    eodhd: str           # EODHD exchange code
    currency: str
    # How EODHD writes a share-class ticker that OpenFIGI writes as e.g. NOVOB:
    # "as_is" (NOVOB), "hyphen" (NOVO-B), or None if not verified (then --symbol).
    share_class: str | None


# Home exchanges by country. Every entry was checked against both services:
# FI: OpenFIGI KONE OYJ-B "KNEBV"/FH = EODHD KNEBV.HE (EUR).
# SE: OpenFIGI VOLVO AB-B SHS "VOLVB"/SS = EODHD VOLV-B.ST (SEK, eodhd.com/exchange/ST).
# DK: OpenFIGI NOVO NORDISK A/S-B "NOVOB"/DC = EODHD NOVO-B.CO, CARLSBERG AS-B "CARLB" =
#     CARL-B.CO (DKK, eodhd.com/exchange/CO).
# NO: OpenFIGI EQUINOR ASA "EQNR"/NO = EODHD EQNR.OL (NOK, eodhd.com/exchange/OL); no
#     share-class listing was checked, so those need --symbol.
# Other countries need --symbol (and --currency).
HOME_EXCHANGES = {
    "FI": Exchange("FH", "HE", "EUR", "as_is"),
    "SE": Exchange("SS", "ST", "SEK", "hyphen"),
    "DK": Exchange("DC", "CO", "DKK", "hyphen"),
    "NO": Exchange("NO", "OL", "NOK", None),
}
EXCHANGE_CURRENCY = {"US": "USD", **{x.eodhd: x.currency for x in HOME_EXCHANGES.values()}}
# EODHD exchange -> the hundredths it quotes in
MINOR_UNIT_EXCHANGES = {"LSE": "GBX", "JSE": "ZAC", "TA": "ILA"}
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


class CallCounter:
    """Calls per day (UTC, as EODHD counts them), kept in a file so the daily limit holds
    across runs. The demo token does not use the account's quota and is counted apart."""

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
        # `from None` and no error text from requests: both contain the URL with the key.
        # No retries, because each one would use up another call.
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


# --- parsing --------------------------------------------------------------------

def parse_closes(rows: list[dict]) -> dict[date, float]:
    """Trading day -> as-traded close. `adjusted_close` is ignored: it is adjusted
    for splits and dividends, so it does not match the per-share figures as reported."""
    out = {}
    for r in rows:
        if r.get("close") is not None:
            out[date.fromisoformat(r["date"])] = float(r["close"])
    return out


def parse_splits(rows: list[dict]) -> list[tuple[date, float]]:
    """[(ex-date, new shares per old share)], e.g. '4.000000/1.000000' -> 4.0."""
    out = []
    for r in rows:
        new, _, old = str(r["split"]).partition("/")
        out.append((date.fromisoformat(r["date"]), float(new) / float(old or 1)))
    return sorted(out)


def close_on(closes: dict[date, float], day: date) -> tuple[date, float] | None:
    """The close of the last trading day on or before `day`, within MAX_GAP_DAYS."""
    for back in range(MAX_GAP_DAYS + 1):
        d = day - timedelta(days=back)
        if d in closes:
            return d, closes[d]
    return None


def split_ratio(splits: list[tuple[date, float]], after: date, until: date) -> float:
    """Product of the splits with an ex-date in (after, until]."""
    ratio = 1.0
    for d, r in splits:
        if after < d <= until:
            ratio *= r
    return ratio


# --- finding the symbol ----------------------------------------------------------

def openfigi_symbol(company: Company, http: HttpClient) -> tuple[str, str]:
    """(EODHD symbol, currency) of the company's common stock on its home exchange,
    found by name. Raises unless exactly one listing matches."""
    home = HOME_EXCHANGES.get(company.country or "")
    if home is None:
        raise PriceSourceError(
            f"no home exchange known for country {company.country!r}; pass --symbol "
            "(EODHD format, e.g. KNEBV.HE)")
    resp = http.session.post(OPENFIGI_SEARCH, json={
        "query": company.name, "exchCode": home.figi, "securityType2": "Common Stock"},
        headers={"Content-Type": "application/json", "User-Agent": GENERIC_USER_AGENT},
        timeout=http.timeout)
    resp.raise_for_status()
    return pick_openfigi(resp.json(), company.name, home)


def pick_openfigi(payload: dict, name: str, home: Exchange) -> tuple[str, str]:
    """The one common-stock listing found, as (EODHD symbol, currency). Several share
    classes (or similar names) are not chosen between: the class whose price matches
    the per-share figures is a judgement call, so --symbol is required."""
    listings = {d["ticker"]: d for d in payload.get("data", [])
                if d.get("securityType2") == "Common Stock"}
    if len(listings) != 1:
        found = ", ".join(f"{t} ({d.get('name')})" for t, d in sorted(listings.items()))
        raise PriceSourceError(f"OpenFIGI: {len(listings)} listings for {name!r}: "
                               f"{found or 'none'}; pass --symbol (EODHD format, e.g. "
                               "VOLV-B.ST)")
    ticker, listing = next(iter(listings.items()))
    cls = SHARE_CLASS.search(listing.get("name", ""))
    if cls and home.share_class != "as_is":
        letter = cls.group(1)
        if home.share_class != "hyphen" or not ticker.endswith(letter) or len(ticker) < 2:
            raise PriceSourceError(
                f"OpenFIGI: {ticker} ({listing.get('name')}) is a share class whose EODHD "
                f"ticker on .{home.eodhd} is not verified; pass --symbol")
        ticker = f"{ticker[:-1]}-{letter}"
    return f"{ticker}.{home.eodhd}", home.currency


def pick_search(results: list[dict], isin: str) -> tuple[str, str]:
    """EODHD search results for an ISIN -> (symbol, currency) of the primary listing."""
    hits = [r for r in results if r.get("ISIN") == isin and r.get("isPrimary")] or \
           [r for r in results if r.get("ISIN") == isin]
    if len(hits) != 1:
        raise PriceSourceError(f"EODHD search: {len(hits)} listings for ISIN {isin}; "
                               "pass --symbol")
    h = hits[0]
    return f"{h['Code']}.{h['Exchange']}", h.get("Currency") or ""


def find_symbol(company: Company, reporting_currency: str, eodhd: Eodhd,
                http: HttpClient, form: str = "") -> tuple[str, str | None]:
    """(EODHD symbol, price currency or None if unknown). `form`: the form of the
    company's latest annual report."""
    ticker = company.ticker
    if ticker and "." in ticker:  # stored by an earlier run
        return ticker, EXCHANGE_CURRENCY.get(ticker.rsplit(".", 1)[1])
    if ticker and company.cik:
        if reporting_currency != "USD" or form.startswith(FOREIGN_FORMS):
            # one ADR can stand for several shares or a part of one, and the filing
            # does not say in a tag how many
            raise PriceSourceError(
                f"{ticker} is a foreign company at the SEC: its US ticker is probably an "
                "ADR, so its price does not match the per-share figures. Pass --symbol "
                "with the home listing, or enter prices by hand")
        return f"{ticker}.US", "USD"
    if company.isin:
        return pick_search(eodhd.search(company.isin), company.isin)
    return openfigi_symbol(company, http)


# --- the prices file -------------------------------------------------------------

def is_manual(row: dict) -> bool:
    return bool(row.get("price")) and not row.get("source", "").startswith(SOURCE_PREFIX)


def _number(value: float, delimiter: str) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text.replace(".", ",") if delimiter == ";" else text


def previous_listing(rows: list[dict]) -> tuple[str, str] | None:
    """(symbol, currency) of the listing the file was filled from last time."""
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


def merge_prices(existing: list[dict], year_ends: dict[int, date], reports: dict[int, date],
                 closes: dict[date, float], splits: list[tuple[date, float]], currency: str,
                 reporting_currency: str, symbol: str, today: date,
                 delimiter: str = ",") -> tuple[list[dict], PriceUpdate]:
    """New rows for the prices file: one per fiscal year (oldest first) and 'latest'.
    `reports` maps a fiscal year to the date its annual report was filed. `currency` may
    be a minor unit such as GBX (pence); prices are written in the major one."""
    currency, divisor = major_currency(currency)
    old = {r.get("fiscal_year", "").lower(): r for r in existing}
    upd = PriceUpdate()
    out = []
    source = f"{SOURCE_PREFIX} {symbol} close as traded, fetched {today.isoformat()}"

    def row(key: str, fy_end: str, price=None, day: date | None = None, split=None) -> dict:
        prev = old.get(key, {})
        retrieved = day.isoformat() if day else ""
        # an exchange rate belongs to one price date and currency
        same_price = (parse_date(prev.get("retrieved", "")), prev.get("currency")) == (
            day, currency)
        fx = prev.get("fx_rate", "") if same_price or not prev.get("price") else ""
        if currency == reporting_currency:
            fx = ""
        elif price is not None and not fx:
            upd.needs_fx.append(key)
        return {**prev, "fiscal_year": key, "fiscal_year_end": fy_end,
                "price": _number(price / divisor, delimiter) if price is not None else "",
                "currency": currency if price is not None else reporting_currency,
                "source": source if price is not None else "",
                "retrieved": retrieved, "fx_rate": fx,
                "split_since_report": _number(split, delimiter) if split else ""}

    others = [r for k, r in old.items() if k != "latest" and k not in map(str, year_ends)]
    for fy in sorted(year_ends):
        key, end = str(fy), year_ends[fy]
        prev = old.get(key)
        if prev and is_manual(prev):
            out.append({**prev, "fiscal_year_end": end.isoformat()})
            upd.kept_manual.append(key)
            continue
        hit = close_on(closes, end)
        filed = reports.get(fy)
        ratio = split_ratio(splits, end, filed) if filed else 1.0
        if hit and ratio != 1:
            upd.blank[key] = (f"the shares were split {ratio:g} for 1 between the year end and the "
                              f"annual report ({filed}), whose figures are per new share; type "
                              f"in the year-end price divided by {ratio:g}")
            hit = None
        if hit:
            out.append(row(key, end.isoformat(), hit[1], hit[0]))
            upd.filled.append(key)
        elif prev and prev.get("price") and key not in upd.blank:
            out.append(prev)  # an earlier EODHD close, outside today's history
        else:
            upd.blank.setdefault(key, "no close returned for the year end")
            out.append(row(key, end.isoformat()))

    prev = old.get("latest")
    if prev and is_manual(prev):
        out.append(prev)
        upd.kept_manual.append("latest")
    elif closes:
        last = max(closes)
        latest_fy = max(reports) if reports else None
        since = reports[latest_fy] if latest_fy else None
        ratio = split_ratio(splits, since, last) if since else 1.0
        out.append(row("latest", "", closes[last], last, ratio if ratio != 1 else None))
        upd.filled.append("latest")
    else:
        upd.blank["latest"] = "no close returned"
        out.append(prev or row("latest", ""))
    return sorted(out[:-1] + others, key=lambda r: int(r["fiscal_year"])) + out[-1:], upd


def report_dates(con: duckdb.DuckDBPyConnection, company_id: str) -> dict[int, date]:
    """Fiscal year -> filing date of its own (first) annual report."""
    return dict(con.execute(
        "SELECT fiscal_year, min(filed_date) FROM filings WHERE company_id = ? "
        "GROUP BY fiscal_year", [company_id]).fetchall())


def latest_form(con: duckdb.DuckDBPyConnection, company_id: str) -> str:
    row = con.execute("SELECT form FROM filings WHERE company_id = ? "
                      "ORDER BY filed_date DESC LIMIT 1", [company_id]).fetchone()
    return (row[0] if row else None) or ""


def resolve_symbol(company: Company, reporting_currency: str, eodhd: Eodhd,
                   http: HttpClient | None = None, symbol: str | None = None,
                   currency: str | None = None, form: str = "",
                   previous: tuple[str, str] | None = None) -> tuple[str, str]:
    """(EODHD symbol, trading currency): the one given, else the one used last time, else
    looked up."""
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
    """Fill the prices file from EODHD's closes for `symbol`."""
    today = today or date.today()
    data = load_company(con, company.company_id, years)
    year_ends = {fy: data.year_end[fy] for fy in data.years}
    start = min(year_ends.values()) - timedelta(days=MAX_GAP_DAYS)
    existing, delimiter = read_price_rows(path) if path.exists() else ([], ",")
    with waiting(f"downloading prices of {symbol} from EODHD"):
        closes = parse_closes(eodhd.eod(symbol, start, today))
        splits = parse_splits(eodhd.splits(symbol))
    rows, upd = merge_prices(existing, year_ends, report_dates(con, company.company_id),
                             closes, splits, currency, data.currency, symbol, today, delimiter)
    write_price_rows(path, rows, delimiter)
    return upd
