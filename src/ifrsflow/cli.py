from __future__ import annotations

import argparse
import logging
import re
import sys
import unicodedata
from datetime import date
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import requests
from xlsxwriter.exceptions import XlsxWriterException

from ifrsflow.assumptions import (
    ASSUMPTIONS_FILE,
    AssumptionFileError,
    load_assumptions,
    write_assumptions,
)
from ifrsflow.company_data import load_company
from ifrsflow.excel import export_company
from ifrsflow.files import read_text
from ifrsflow.http import ConfigError, SlowServerError, UnreachableError
from ifrsflow.models import Company, SourceDataError
from ifrsflow.pipeline import IngestResult, find_company, ingest, stored_company
from ifrsflow.pricefile import PriceFileError, read_price_rows, write_price_template
from ifrsflow.prices import (
    CallCounter,
    DailyLimitReached,
    Eodhd,
    PriceSourceError,
    api_key,
    daily_limit,
    latest_form,
    previous_listing,
    resolve_symbol,
    update_prices,
)
from ifrsflow.resolver import CompanyNotFoundError, download_ticker_file
from ifrsflow.storage import DEFAULT_DB, init_db, last_updates, note_update
from ifrsflow.tags import HELPER_ITEMS

PRICE_YEARS = 10  # the prices of this many years cost no more calls than those of one

# Errors with a message for the user. In a list of companies they skip one of them.
EXPECTED_ERRORS = (CompanyNotFoundError, LookupError, OSError, ConfigError, SourceDataError,
                   PriceFileError, AssumptionFileError, PriceSourceError, requests.RequestException,
                   XlsxWriterException)


# The server does not answer, or answers that it has a problem of its own
def _is_down(exc: Exception) -> bool:
    if isinstance(exc, requests.HTTPError):
        return exc.response is not None and exc.response.status_code >= 500
    return isinstance(exc, (requests.ConnectionError, requests.Timeout))


def _message(exc: Exception) -> str:
    if _is_down(exc) and not isinstance(exc, (SlowServerError, UnreachableError)):
        request = getattr(exc, "request", None)
        host = urlparse(request.url).netloc if request is not None else "the server"
        return (f"could not reach {host}; the site may be down, or check your internet "
                "connection. Try again later")
    return str(exc)


def _queries(args) -> list[str]:
    queries = list(args.query)
    if args.file:
        for line in read_text(args.file).splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                queries.append(line)
    if not queries:
        sys.exit("error: give at least one company, or --file")
    return queries


def cmd_fetch(args) -> int:
    queries = _queries(args)
    if (args.symbol or args.currency) and len(queries) > 1:
        sys.exit("error: --symbol and --currency are for one company at a time")
    con = init_db(args.db)
    prices = None if args.no_prices else PriceStep(download=not args.offline)
    failed = 0
    for query in queries:
        try:
            company = _download(con, query, args.offline, args.show_failures)
        except EXPECTED_ERRORS as exc:
            print(f"error: {query}: {_message(exc)}", file=sys.stderr)
            failed += 1
            continue
        if prices:
            prices.fill(con, company, query, symbol=args.symbol, currency=args.currency)
    if prices:
        prices.finish()
    return 1 if failed else 0


# If the site is down, the figures stored earlier will do
def _download(con, query: str, offline: bool, show_failures: int = 0) -> Company:
    stored = stored_company(con, query)
    try:
        result = ingest(stored or find_company(query, offline), con, offline=offline)
    except requests.RequestException as exc:
        if not (stored and _is_down(exc)):
            raise
        print(f"{stored.name}: {_message(exc)}.\n  Going on with the figures stored earlier.",
              file=sys.stderr)
        return stored
    _print_result(result, show_failures)
    return stored_company(con, result.company.company_id)


# Fills the prices files of the companies downloaded in one run. The figures are stored already, so
# a missing price gives a note and not an error.
class PriceStep:
    def __init__(self, download: bool) -> None:
        self.eodhd: Eodhd | None = None
        self.stopped: Exception | None = None  # why no company gets prices any more
        self.no_price = False  # a company has no latest price
        if download:
            try:
                self.eodhd = _eodhd()
            except ConfigError as exc:
                self.stopped = exc

    def fill(self, con, company: Company, query: str, *, symbol: str | None = None,
             currency: str | None = None, years: int = PRICE_YEARS) -> None:
        path = _price_path(company)
        try:
            if self.eodhd and not self.stopped:
                _fill_prices(con, company, path, self.eodhd, symbol, currency, years)
                note_update(con, company.company_id, "prices", date.today())
        except DailyLimitReached as exc:
            self.stopped = exc
        except EXPECTED_ERRORS as exc:
            print(f"  no prices: {_message(exc)}")
            if "--symbol" in str(exc) or "--currency" in str(exc):
                print(f'  like this: ifrsflow fetch "{query}" --symbol ... --currency ...')
        if not path.exists():
            _write_template(con, company, path, years)
        if not _has_latest_price(path):
            self.no_price = True

    def finish(self) -> None:
        if self.eodhd:
            _print_calls(self.eodhd)
        # without a key, prices typed in by hand are enough
        if self.stopped and (self.eodhd or self.no_price):
            print(f"prices not downloaded: {self.stopped}")


def _has_latest_price(path: Path) -> bool:
    return path.exists() and any(row["fiscal_year"] == "latest" and row["price"]
                                 for row in read_price_rows(path)[0])


def _write_template(con, company: Company, path: Path, years: int) -> None:
    write_price_template(con, company, path, years=years)
    note_update(con, company.company_id, "prices", None)  # so that they are still downloaded
    print(f"wrote {path}: type in the share prices that are missing (closing price on each "
          "fiscal year end, and a latest one)")
    data = load_company(con, company.company_id, years)
    # such as ASML: the figures are in EUR and the share is traded in USD
    if company.cik and data.currency != "USD":
        print(f"  the figures are in {data.currency}: for a price in USD, change the currency column "
              f"to USD and type the exchange rate (fx_rate, 1 USD in {data.currency})")
    if data.may_have_adrs:
        print("  the US price may be that of an ADR, which can stand for several shares: type how "
              "many (shares_per_adr, 5 for TSMC)")


def _print_result(result: IngestResult, show_failures: int) -> None:
    company, failures = result.company, result.failures
    words = {"pass": "passed", "fail": "found a missing or inconsistent figure",
             "skip": "could not be done"}
    checks = ", ".join(f"{result.checks[status]} {word}" for status, word in words.items()
                       if result.checks.get(status))
    print(f"{company.name} [{company.company_id}, {company.accounting_standard}] via "
          f"{result.source}: {result.filings} filings, {result.rows} rows; checks: {checks}")
    for f in failures[:show_failures]:
        print(f"    fail {f['check_name']} {f['filing_id']} {f['period_end']}: "
              f"{f['detail'] or ''}")
    if len(failures) > show_failures:
        print("  The workbook is still made. To list what was found: ifrsflow fetch "
              f'"{company.ticker or company.name}" --offline --no-prices '
              f"--show-failures {len(failures)}")


def cmd_show(args) -> int:
    if not Path(args.db).exists():
        raise FileNotFoundError(f"no database at {args.db}; run this in the project folder, "
                                "after `ifrsflow excel` or `ifrsflow fetch`")
    con = init_db(args.db)
    company = stored_company(con, args.query)
    if company is None:
        raise LookupError(f"nothing stored for {args.query!r}; run `ifrsflow fetch "
                          f"\"{args.query}\"` first")
    currency, table = _stored_figures(con, company, args.as_of)
    years = sorted({fy for values in table.values() for fy in values})[-args.years:]
    print(f"{company.name} ({company.company_id}), millions {currency} (per share as is)"
          + (f", as filed by {args.as_of}" if args.as_of else ""))
    width = max(len(item) for _, item in table)
    current = None
    for (statement, item), values in table.items():
        if not any(fy in values for fy in years):
            continue
        if statement != current:
            print(f"\n{statement:<{width}}" + "".join(f"{fy:>12}" for fy in years))
            current = statement
        print(f"{item:<{width}}" + "".join(f"{values.get(fy, '-'):>12}" for fy in years))
    return 0


# The currency, and {(statement, item): {fiscal year: figure as text}}
def _stored_figures(con, company: Company,
                    as_of: date | None) -> tuple[str, dict[tuple[str, str], dict[int, str]]]:
    # argparse has parsed the date, so nothing else can end up in the SQL
    view = f"financials_as_of(DATE '{as_of}')" if as_of else "financials_latest"
    rows = con.execute(
        "SELECT statement, item, fiscal_year, value, split_part(unit, '/', 1) "
        f"FROM {view} WHERE company_id = ? AND unit <> 'shares' AND NOT list_contains(?, item) "
        "ORDER BY statement DESC, item, fiscal_year, period_end",
        [company.company_id, list(HELPER_ITEMS)]).fetchall()
    if not rows:
        first = con.execute("SELECT min(filed_date) FROM filings WHERE company_id = ?",
                            [company.company_id]).fetchone()[0]
        raise LookupError(f"{company.name} had no stored filing by {as_of}; the first one "
                          f"is from {first}")
    currency = max(rows, key=lambda r: r[2])[4]
    table: dict[tuple[str, str], dict[int, str]] = {}
    for statement, item, fy, value, unit in rows:  # the latest period end of a year is last
        if unit == currency:  # amounts in an earlier currency are left out
            table.setdefault((statement, item), {})[fy] = (
                f"{value:,.2f}" if statement == "pershare" else f"{round(value / 1e6) + 0:,}")
    return currency, table


_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "ß": "ss", "ł": "l", "Ł": "L"})


# KONE OYJ -> KONE_OYJ
def _name_stem(company: Company) -> str:
    text = unicodedata.normalize("NFKD", company.name.translate(_LETTERS))
    stem = re.sub(r"[^A-Za-z0-9]+", "_", text.encode("ascii", "ignore").decode()).strip("_")
    return stem or company.lei or company.cik or "company"


def _file_stem(company: Company) -> str:
    return company.ticker if company.cik and company.ticker else _name_stem(company)


# prices/<ticker>.csv for companies at the SEC, prices/<name>.csv for others. An existing file is
# used under either name.
def _price_path(company: Company) -> Path:
    paths = [Path("prices") / f"{stem}.csv"
             for stem in (company.ticker, _name_stem(company)) if stem]
    return next((p for p in paths if p.exists()), Path("prices") / f"{_file_stem(company)}.csv")


# A row that is blank after a download is fine: that price was not to be had
def _has_price_rows(con, company: Company, years: int) -> bool:
    path = _price_path(company)
    if not path.exists():
        return False
    rows = {row["fiscal_year"] for row in read_price_rows(path)[0]}
    return rows >= {"latest", *map(str, load_company(con, company.company_id, years).years)}


# Downloads what has not been downloaded today: the reports, the prices or both
def _update(con, args, stored: Company | None) -> Company:
    reports_on, prices_on = last_updates(con, stored.company_id) if stored else (None, None)
    company, today = stored, date.today()
    if args.refresh or reports_on != today:
        try:
            company = _download(con, args.query, args.offline)
        except EXPECTED_ERRORS as exc:
            if not stored or args.refresh:
                raise
            print(f"warning: the figures were NOT updated: {_message(exc)}\n  Using the ones "
                  "stored earlier; there may be newer reports.", file=sys.stderr)
    years = max(args.years, PRICE_YEARS)
    if not args.prices and (args.refresh or prices_on != today
                            or not _has_price_rows(con, company, years)):
        step = PriceStep(download=not args.offline)
        step.fill(con, company, args.query, years=years)
        step.finish()
    return company


def cmd_excel(args) -> int:
    if args.prices and not args.prices.exists():
        raise FileNotFoundError(f"no prices file at {args.prices}")
    con = init_db(args.db)
    company = stored_company(con, args.query)
    if company is None or args.refresh or not args.offline:
        company = _update(con, args, company)
    prices = args.prices or _price_path(company)
    if not prices.exists():
        _write_template(con, company, prices, max(args.years, PRICE_YEARS))
    if not ASSUMPTIONS_FILE.exists():
        write_assumptions(ASSUMPTIONS_FILE)
        print(f"wrote {ASSUMPTIONS_FILE}: the bond yield, discount rate and growth limits for the "
              "Graham and DCF values; change them there")
    assumptions = load_assumptions(ASSUMPTIONS_FILE)
    missing: dict[str, str] = {}
    out = args.out or Path("exports") / f"{_file_stem(company)}.xlsx"
    path = export_company(con, company, out, years=args.years, prices_csv=prices, missing=missing,
                          assumptions=assumptions)
    print(f"saved {path} (prices from {prices})")
    _print_missing(missing)
    return 0


def _print_missing(missing: dict[str, str]) -> None:
    if "latest" in missing:
        print(f"blank in the latest valuation: {missing['latest']}")
    if set(missing) - {"latest"}:
        print("some earlier years have blanks too: see Missing inputs on the Valuation sheet")


def _eodhd() -> Eodhd:
    return Eodhd(api_key(), counter=CallCounter(limit=daily_limit()))


def _fill_prices(con, company: Company, path: Path, eodhd: Eodhd, symbol: str | None,
                 currency: str | None, years: int) -> None:
    previous = previous_listing(read_price_rows(path)[0]) if path.exists() else None
    data = load_company(con, company.company_id, years)
    symbol, currency = resolve_symbol(
        company, data.currency, eodhd, symbol=symbol, currency=currency,
        form=latest_form(con, company.company_id), previous=previous)
    update = update_prices(con, company, path, eodhd, symbol, currency, years=years)
    if not company.cik and symbol != company.ticker:  # shown as the Ticker on the Summary
        con.execute("UPDATE companies SET ticker = ? WHERE company_id = ?",
                    [symbol, company.company_id])
        print(f"stored ticker {symbol} for {company.name}")
    print(f"wrote {path} from EODHD {symbol}: filled {', '.join(update.filled) or 'nothing'}")
    if update.kept_manual:
        print(f"  kept prices entered by hand: {', '.join(update.kept_manual)}")
    for column, reason in update.blank.items():
        print(f"  left blank: {column} ({reason})")
    if update.needs_fx:
        print(f"  fill in fx_rate (to {data.currency}) for: {', '.join(update.needs_fx)}")


def _print_calls(eodhd: Eodhd) -> None:
    counter, demo = eodhd.counter, eodhd.token == "demo"
    print(f"EODHD calls: {counter.made} this run, {counter.used('demo' if demo else 'key')} of "
          f"{counter.limit} today"
          + (" (demo token, not counted against the limit)" if demo else ""))


def cmd_update_tickers(args) -> int:
    print(f"saved {download_ticker_file()}")
    return 0


def cmd_help(args) -> int:
    _parser().print_help()
    return 0


def _years(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of years like 10")
    return int(text)


def _workbook(text: str) -> Path:
    path = Path(text)
    if not path.suffix:
        return path.with_name(f"{path.name}.xlsx")
    if path.suffix.lower() != ".xlsx":
        raise argparse.ArgumentTypeError(f"{text!r} must end in .xlsx, as the file is an Excel "
                                         "workbook")
    return path


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a date like 2024-12-31") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ifrsflow", description="Company annual reports to a database and Excel.",
        epilog="`ifrsflow fetch --help` shows the options of fetch, and so on.")
    parser.set_defaults(func=cmd_help)  # when no command is given
    parser.add_argument("--version", action="version", version=f"ifrsflow {version('ifrsflow')}")
    parser.add_argument("--db", default=DEFAULT_DB, help="DuckDB file (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", title="commands", metavar="COMMAND")
    company_help = "company name, LEI, ISIN or US ticker"

    fetch = sub.add_parser("fetch", help="download annual figures and fill the prices file "
                                          "(prices need EODHD_API_KEY in .env)")
    fetch.add_argument("query", nargs="*", help=company_help)
    fetch.add_argument("--file", help="text file with one company per line (# comments)")
    fetch.add_argument("--offline", action="store_true",
                       help="rebuild from data/raw/ without network access")
    fetch.add_argument("--no-prices", action="store_true",
                       help="leave the prices file as it is (saves 2 EODHD calls per company)")
    fetch.add_argument("--symbol", help="the share to use for prices, in EODHD format, e.g. "
                                        "VOLV-B.ST (default: looked up, or the one used before)")
    fetch.add_argument("--currency", help="trading currency of --symbol, e.g. CHF, or GBX for "
                                          "pence (known for the US and Nordic exchanges)")
    fetch.add_argument("--show-failures", type=int, default=5, metavar="N",
                       help="print up to N failed checks per company")
    fetch.set_defaults(func=cmd_fetch)

    xl = sub.add_parser("excel", help="write a company's Excel workbook with ratios and charts "
                                      "(does `fetch` first, once a day, so that the figures "
                                      "and the price are the newest)")
    xl.add_argument("query", help=company_help)
    xl.add_argument("--out", type=_workbook, help="output file (default: exports/<name>.xlsx)")
    xl.add_argument("--years", type=_years, default=10, help="most recent N fiscal years")
    xl.add_argument("--refresh", action="store_true",
                    help="download the latest data also if that was done today")
    xl.add_argument("--offline", action="store_true", help="use only data downloaded earlier")
    xl.add_argument("--prices", type=Path,
                    help="prices file (default: prices/<name>.csv, created to fill in if missing)")
    xl.set_defaults(func=cmd_excel)

    show = sub.add_parser("show", help="print a company's stored annual figures")
    show.add_argument("query", help=company_help)
    show.add_argument("--as-of", type=_date, metavar="YYYY-MM-DD",
                      help="only what had been filed by this date")
    show.add_argument("--years", type=_years, default=6, help="most recent N fiscal years")
    show.set_defaults(func=cmd_show)

    sub.add_parser("update-tickers", help="download SEC's list of tickers again").set_defaults(
        func=cmd_update_tickers)

    sub.add_parser("help", help="show this list").set_defaults(func=cmd_help)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    logging.basicConfig(format="%(message)s")  # progress and warnings, to stderr
    logging.getLogger("ifrsflow").setLevel(logging.INFO)
    for stream in (sys.stdout, sys.stderr):  # a Windows console may lack some letters
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        code = args.func(args)
    except duckdb.IOException as exc:
        if "lock" not in str(exc).lower() and "being used" not in str(exc).lower():
            raise
        sys.exit(f"error: {args.db} is open in another program; close it and try again")
    except EXPECTED_ERRORS as exc:
        sys.exit(f"error: {_message(exc)}")
    except KeyboardInterrupt:
        sys.exit("stopped")
    sys.exit(code)


if __name__ == "__main__":
    main()
