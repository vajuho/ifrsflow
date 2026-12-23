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

from ifrsflow.company_data import load_company
from ifrsflow.excel import export_company
from ifrsflow.files import read_text
from ifrsflow.http import ConfigError
from ifrsflow.models import Company, SourceDataError
from ifrsflow.normalize import COMPANY_DEBT
from ifrsflow.pipeline import IngestResult, find_company, ingest, stored_company
from ifrsflow.pricefile import PriceFileError, read_price_rows, write_price_template
from ifrsflow.prices import (
    CallCounter,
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
from ifrsflow.storage import DEFAULT_DB, init_db

# Errors with a message for the user. In a batch they skip one company.
EXPECTED_ERRORS = (CompanyNotFoundError, LookupError, OSError, ConfigError, SourceDataError,
                   PriceFileError, PriceSourceError, requests.RequestException,
                   XlsxWriterException)


def _message(exc: Exception) -> str:
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        host = urlparse(exc.request.url).netloc if exc.request is not None else "the server"
        return f"could not reach {host}; check your internet connection and try again"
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
    con = init_db(args.db)
    failed = 0
    for q in queries:
        try:
            stored = stored_company(con, q)
            _print_result(ingest(stored or find_company(q, args.offline), con,
                                 offline=args.offline), args.show_failures)
        except EXPECTED_ERRORS as exc:
            print(f"error: {q}: {_message(exc)}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


def _print_result(res: IngestResult, show_failures: int) -> None:
    c = res.company
    checks = ", ".join(f"{k} {v}" for k, v in sorted(res.checks.items()))
    print(f"{c.name} [{c.company_id}, {c.accounting_standard}] via {res.source}: "
          f"{res.filings} filings, {res.rows} rows; checks: {checks}")
    for f in res.failures[:show_failures]:
        print(f"    fail {f['check_name']} {f['filing_id']} {f['period_end']}: "
              f"{f['detail'] or ''}")


def cmd_show(args) -> int:
    if not Path(args.db).exists():
        raise FileNotFoundError(f"no database at {args.db}; run this in the project folder, "
                                "after `ifrsflow excel` or `ifrsflow fetch`")
    con = init_db(args.db)
    company = stored_company(con, args.query)
    if company is None:
        raise LookupError(f"nothing stored for {args.query!r}; run `ifrsflow fetch "
                          f"\"{args.query}\"` first")
    # argparse has parsed the date, so nothing else can end up in the SQL
    view = f"financials_as_of(DATE '{args.as_of}')" if args.as_of else "financials_latest"
    rows = con.execute(
        "SELECT statement, item, fiscal_year, value, split_part(unit, '/', 1) "
        f"FROM {view} WHERE company_id = ? AND unit <> 'shares' AND item <> ? "
        "ORDER BY statement DESC, item, fiscal_year, period_end",
        [company.company_id, COMPANY_DEBT]).fetchall()
    if not rows:
        first = con.execute("SELECT min(filed_date) FROM filings WHERE company_id = ?",
                            [company.company_id]).fetchone()[0]
        raise LookupError(f"{company.name} had no stored filing by {args.as_of}; the first one "
                          f"is from {first}")
    currency = max(rows, key=lambda r: r[2])[4]  # amounts in an earlier currency are left out
    rows = [r for r in rows if r[4] == currency]
    years = sorted({r[2] for r in rows})[-args.years:]
    table: dict[tuple[str, str], dict[int, str]] = {}
    for statement, item, fy, value, _ in rows:  # the latest period end of a year is last
        table.setdefault((statement, item), {})[fy] = (
            f"{value:,.2f}" if statement == "pershare" else f"{round(value / 1e6) + 0:,}")
    print(f"{company.name} ({company.company_id}), millions {currency} "
          "(per share as is)"
          + (f", as filed by {args.as_of}" if args.as_of else ""))
    width = max(len(item) for _, item in table)
    current = None
    for (statement, item), values in table.items():
        if not any(fy in values for fy in years):
            continue
        if statement != current:
            print(f"\n{statement:<{width}}" + "".join(f"{fy:>12}" for fy in years))
            current = statement
        print(f"{item:<{width}}" + "".join(
            f"{values.get(fy, '-'):>12}" for fy in years))
    return 0


def _get_company(con, query: str, offline: bool, refresh: bool = False) -> Company:
    """The company as stored (with any ticker saved by `prices`), fetched first if new."""
    company = stored_company(con, query)
    if company is None or refresh:
        result = ingest(company or find_company(query, offline), con, offline=offline)
        company = stored_company(con, result.company.company_id)
    return company


_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "ß": "ss", "ł": "l", "Ł": "L"})


def _name_stem(company: Company) -> str:
    """The company's name as a file name: "KONE OYJ" -> "KONE_OYJ"."""
    text = unicodedata.normalize("NFKD", company.name.translate(_LETTERS))
    stem = re.sub(r"[^A-Za-z0-9]+", "_", text.encode("ascii", "ignore").decode()).strip("_")
    return stem or company.lei or company.cik or "company"


def _file_stem(company: Company) -> str:
    return company.ticker if company.cik and company.ticker else _name_stem(company)


def _price_path(company: Company) -> Path:
    """prices/<ticker>.csv for companies at the SEC, prices/<name>.csv for others. A file
    under the other name is used if it exists."""
    paths = [Path("prices") / f"{stem}.csv"
             for stem in (company.ticker, _name_stem(company)) if stem]
    return next((p for p in paths if p.exists()), Path("prices") / f"{_file_stem(company)}.csv")


def cmd_excel(args) -> int:
    con = init_db(args.db)
    company = _get_company(con, args.query, args.offline, args.refresh)
    prices = args.prices or _price_path(company)
    if not prices.exists():
        if args.prices:
            raise FileNotFoundError(f"no prices file at {prices}")
        write_price_template(con, company, prices, years=args.years)
        print(f"wrote {prices}: fill in the share prices (closing price on each fiscal "
              "year end, and a latest one), then run this again")
    missing: dict[str, str] = {}
    path = export_company(con, company, args.out or Path("exports") / f"{_file_stem(company)}.xlsx",
                          years=args.years, prices_csv=prices, missing=missing)
    print(f"saved {path} (prices from {prices})")
    _print_missing(missing)
    return 0


def _print_missing(missing: dict[str, str]) -> None:
    """Neighbouring years with the same missing inputs on one line, "2016-2023: ..."."""
    if not missing:
        return
    print("blank valuation inputs (see the Missing inputs row on the Valuation sheet):")
    groups: list[tuple[list[str], str]] = []
    for column, text in missing.items():
        follows = (groups and groups[-1][1] == text and column != "latest"
                   and int(column) == int(groups[-1][0][-1]) + 1)
        if follows:
            groups[-1][0].append(column)
        else:
            groups.append(([column], text))
    for columns, text in groups:
        label = columns[0] if len(columns) == 1 else f"{columns[0]}-{columns[-1]}"
        print(f"  {label}: {text}")


def cmd_prices(args) -> int:
    key = api_key()  # before any download
    con = init_db(args.db)
    company = _get_company(con, args.query, args.offline)
    path = args.prices or _price_path(company)
    previous = previous_listing(read_price_rows(path)[0]) if path.exists() else None
    data = load_company(con, company.company_id, args.years)
    eodhd = Eodhd(key, counter=CallCounter(limit=daily_limit()))
    symbol, currency = resolve_symbol(
        company, data.currency, eodhd, symbol=args.symbol, currency=args.currency,
        form=latest_form(con, company.company_id), previous=previous)
    upd = update_prices(con, company, path, eodhd, symbol, currency, years=args.years)
    if not company.cik and symbol != company.ticker:  # shown as the Ticker on the Summary
        con.execute("UPDATE companies SET ticker = ? WHERE company_id = ?",
                    [symbol, company.company_id])
        print(f"stored ticker {symbol} for {company.name}")
    print(f"wrote {path} from EODHD {symbol}: filled {', '.join(upd.filled) or 'nothing'}")
    if upd.kept_manual:
        print(f"  kept prices entered by hand: {', '.join(upd.kept_manual)}")
    for key, reason in upd.blank.items():
        print(f"  left blank: {key} ({reason})")
    if upd.needs_fx:
        print(f"  fill in fx_rate (to {data.currency}) for: {', '.join(upd.needs_fx)}")
    counter = eodhd.counter
    label = "demo" if eodhd.token == "demo" else "key"
    print(f"EODHD calls: {counter.made} this run, {counter.used(label)} of "
          f"{counter.limit} today" + (" (demo token, not counted against the limit)"
                                      if label == "demo" else ""))
    return 0


def cmd_update_tickers(args) -> int:
    print(f"saved {download_ticker_file()}")
    return 0


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a date like 2024-12-31") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ifrsflow", description="Company annual reports to a database and Excel.")
    parser.add_argument("--version", action="version", version=f"ifrsflow {version('ifrsflow')}")
    parser.add_argument("--db", default=DEFAULT_DB, help="DuckDB file (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)
    company_help = "company name, LEI, ISIN or US ticker"

    xl = sub.add_parser("excel", help="write a company's Excel workbook with ratios and charts "
                                      "(downloads the figures first if needed)")
    xl.add_argument("query", help=company_help)
    xl.add_argument("--out", type=Path, help="output file (default: exports/<name>.xlsx)")
    xl.add_argument("--years", type=_positive, default=10, help="most recent N fiscal years")
    xl.add_argument("--refresh", action="store_true", help="download the latest data first")
    xl.add_argument("--offline", action="store_true", help="use only data downloaded earlier")
    xl.add_argument("--prices", type=Path,
                    help="prices file (default: prices/<name>.csv, created to fill in if missing)")
    xl.set_defaults(func=cmd_excel)

    pr = sub.add_parser("prices", help="fill the prices file with closing prices from EODHD "
                                       "(EODHD_API_KEY in .env; prices entered by hand are kept)")
    pr.add_argument("query", help=company_help)
    pr.add_argument("--symbol", help="EODHD symbol to use, e.g. KNEBV.HE (default: looked up)")
    pr.add_argument("--currency", help="trading currency of --symbol, e.g. CHF, or GBX for "
                                       "pence (known for the US and Nordic exchanges)")
    pr.add_argument("--years", type=_positive, default=10, help="most recent N fiscal years")
    pr.add_argument("--prices", type=Path, help="prices file (default: prices/<name>.csv)")
    pr.add_argument("--offline", action="store_true",
                    help="use only downloaded reports if the company is not stored yet")
    pr.set_defaults(func=cmd_prices)

    fetch = sub.add_parser("fetch", help="download, store and check annual figures")
    fetch.add_argument("query", nargs="*", help=company_help)
    fetch.add_argument("--file", help="text file with one company per line (# comments)")
    fetch.add_argument("--offline", action="store_true",
                       help="rebuild from data/raw/ without network access")
    fetch.add_argument("--show-failures", type=int, default=5, metavar="N",
                       help="print up to N failed checks per company")
    fetch.set_defaults(func=cmd_fetch)

    show = sub.add_parser("show", help="print a company's stored annual figures")
    show.add_argument("query", help=company_help)
    show.add_argument("--as-of", type=_date, metavar="YYYY-MM-DD",
                      help="only what had been filed by this date")
    show.add_argument("--years", type=_positive, default=6, help="most recent N fiscal years")
    show.set_defaults(func=cmd_show)

    upd = sub.add_parser("update-tickers", help="download SEC's list of tickers again")
    upd.set_defaults(func=cmd_update_tickers)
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
