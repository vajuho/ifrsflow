from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

import requests

from ifrsflow.company_data import load_company
from ifrsflow.excel import export_company
from ifrsflow.http import ConfigError
from ifrsflow.models import Company
from ifrsflow.pipeline import ensure_ticker_map, ingest
from ifrsflow.pricefile import PriceFileError, write_price_template
from ifrsflow.prices import (
    CallCounter,
    Eodhd,
    PriceSourceError,
    api_key,
    resolve_symbol,
    update_prices,
)
from ifrsflow.resolver import CompanyNotFoundError, download_ticker_file, resolve
from ifrsflow.storage import DEFAULT_DB, init_db

# Errors that skip one company in a batch instead of aborting the run.
EXPECTED_ERRORS = (CompanyNotFoundError, LookupError, FileNotFoundError, ConfigError,
                   PriceFileError, PriceSourceError, requests.RequestException)


def _queries(args) -> list[str]:
    queries = list(args.query)
    if args.file:
        for line in Path(args.file).read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                queries.append(line)
    if not queries:
        sys.exit("give at least one company, or --file")
    return queries


def cmd_fetch(args) -> int:
    con = init_db(args.db)
    failed = 0
    for q in _queries(args):
        try:
            res = ingest(q, con, offline=args.offline)
        except EXPECTED_ERRORS as exc:
            print(f"error: {q}: {exc}", file=sys.stderr)
            failed += 1
            continue
        c = res.company
        if not res.rows:
            print(f"error: {q}: {c.name} ({c.company_id}) has no annual-report figures "
                  f"in {res.source}", file=sys.stderr)
            failed += 1
            continue
        checks = ", ".join(f"{k} {v}" for k, v in sorted(res.checks.items()))
        print(f"{c.name} [{c.company_id}, {c.accounting_standard}] via {res.source}: "
              f"{res.filings} filings, {res.rows} rows; checks: {checks}")
        for f in res.failures[: args.show_failures]:
            print(f"    fail {f['check_name']} {f['filing_id']} {f['period_end']}: "
                  f"{f['detail'] or ''}")
    return 1 if failed else 0


def cmd_show(args) -> int:
    try:
        company = resolve(args.query, ensure_ticker_map(offline=True))
    except EXPECTED_ERRORS as exc:
        sys.exit(f"error: {exc}")
    con = init_db(args.db)
    # parsed first so that only a valid date ends up in the SQL
    as_of = date.fromisoformat(args.as_of) if args.as_of else None
    view = f"financials_as_of(DATE '{as_of}')" if as_of else "financials_latest"
    df = con.execute(
        f"SELECT fiscal_year, statement, item, value / 1e6 AS value, unit FROM {view} "
        "WHERE company_id = ? AND statement IN ('income', 'balance', 'cashflow') "
        "ORDER BY statement DESC, item, fiscal_year, period_end",
        [company.company_id],
    ).df()
    if df.empty:
        print(f"No data for {company.name}; run `ifrsflow fetch {args.query}` first.")
        return 1
    table = df.pivot_table(index=["statement", "item"], columns="fiscal_year",
                           values="value", aggfunc="last")  # latest period_end in a year
    table = table[table.columns[-args.years:]]
    unit = ", ".join(sorted(df["unit"].unique()))
    print(f"{company.name} ({company.company_id}), millions {unit}"
          + (f", as filed by {args.as_of}" if args.as_of else ""))
    print(table.to_string(float_format=lambda v: f"{v:,.0f}"))
    return 0


def _stored_company(con, query: str, offline: bool, refresh: bool = False) -> Company:
    """The company as stored (with any ticker saved by `prices`), fetched first if new."""
    company = resolve(query, ensure_ticker_map(offline=offline))
    if refresh or con.execute("SELECT 1 FROM companies WHERE company_id = ?",
                              [company.company_id]).fetchone() is None:
        company = ingest(query, con, offline=offline).company
    return Company(*con.execute("SELECT * FROM companies WHERE company_id = ?",
                                [company.company_id]).fetchone())


def _file_stems(company: Company) -> list[str]:
    name = re.sub(r"[^A-Za-z0-9]+", "_", company.name).strip("_")
    return [company.ticker, name] if company.ticker else [name]


def _price_path(company: Company) -> Path:
    """prices/<ticker or name>.csv; a file named after the company from before its
    ticker was stored is still used."""
    paths = [Path("prices") / f"{stem}.csv" for stem in _file_stems(company)]
    return next((p for p in paths if p.exists()), paths[0])


def cmd_excel(args) -> int:
    con = init_db(args.db)
    try:
        company = _stored_company(con, args.query, args.offline, args.refresh)
        name = _file_stems(company)[0]
        prices = Path(args.prices) if args.prices else _price_path(company)
        if not prices.exists() and not args.prices:
            write_price_template(con, company, prices, years=args.years)
            print(f"wrote {prices}: fill in the share prices (closing price on each fiscal "
                  "year end, and a latest one), then run this again")
        missing: dict[str, str] = {}
        path = export_company(con, company, Path(args.out or f"exports/{name}.xlsx"),
                              years=args.years, prices_csv=prices, missing=missing)
    except EXPECTED_ERRORS as exc:
        sys.exit(f"error: {exc}")
    print(f"saved {path}" + (f" (prices from {prices})" if prices.exists() else ""))
    _print_missing(missing)
    return 0


def _print_missing(missing: dict[str, str]) -> None:
    """Columns with the same missing inputs on one line, e.g. "2016-2023: ..."."""
    if not missing:
        return
    print("blank valuation inputs (see the Missing inputs row on the Valuation sheet):")
    groups: list[tuple[list[str], str]] = []
    for column, text in missing.items():
        if groups and groups[-1][1] == text and column != "latest":
            groups[-1][0].append(column)
        else:
            groups.append(([column], text))
    for columns, text in groups:
        label = columns[0] if len(columns) == 1 else f"{columns[0]}-{columns[-1]}"
        print(f"  {label}: {text}")


def cmd_prices(args) -> int:
    con = init_db(args.db)
    try:
        company = _stored_company(con, args.query, args.offline)
        path = Path(args.prices) if args.prices else _price_path(company)
        data = load_company(con, company.company_id, args.years)
        if not data.years:
            raise LookupError(f"No stored figures for {company.name}")
        counter = CallCounter()
        eodhd = Eodhd(api_key(), counter=counter)
        symbol, currency = resolve_symbol(company, data.currency, eodhd, symbol=args.symbol,
                                          currency=args.currency)
        if not company.ticker:  # ESEF filers: shown as the Ticker on the Summary
            con.execute("UPDATE companies SET ticker = ? WHERE company_id = ?",
                        [symbol, company.company_id])
            print(f"stored ticker {symbol} for {company.name}")
        upd = update_prices(con, company, path, eodhd, symbol, currency, years=args.years)
    except EXPECTED_ERRORS as exc:
        sys.exit(f"error: {exc}")
    print(f"wrote {path} from EODHD {symbol}: filled {', '.join(upd.filled) or 'nothing'}")
    if upd.kept_manual:
        print(f"  kept prices entered by hand: {', '.join(upd.kept_manual)}")
    for key, reason in upd.blank.items():
        print(f"  left blank: {key} ({reason})")
    label = "demo" if eodhd.token == "demo" else "key"
    print(f"EODHD calls: {counter.made} this run, {counter.used(label)} of "
          f"{counter.limit} today" + (" (demo token, not counted against the limit)"
                                      if label == "demo" else ""))
    return 0


def cmd_update_tickers(args) -> int:
    try:
        path = download_ticker_file()
    except (ConfigError, requests.RequestException) as exc:
        sys.exit(f"error: {exc}")
    print(f"saved {path}")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ifrsflow")
    parser.add_argument("--db", default=DEFAULT_DB, help="DuckDB file (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="fetch, normalize, store and validate financials")
    fetch.add_argument("query", nargs="*", help="ticker, LEI, ISIN or company name")
    fetch.add_argument("--file", help="text file with one query per line (# comments)")
    fetch.add_argument("--offline", action="store_true",
                       help="re-normalize from data/raw/ without network access")
    fetch.add_argument("--show-failures", type=int, default=5, metavar="N",
                       help="print up to N failed checks per company")
    fetch.set_defaults(func=cmd_fetch)

    show = sub.add_parser("show", help="print stored annual figures for a company")
    show.add_argument("query")
    show.add_argument("--as-of", help="point-in-time: only filings filed by this date")
    show.add_argument("--years", type=int, default=6)
    show.set_defaults(func=cmd_show)

    xl = sub.add_parser("excel", help="export a company to an Excel workbook with ratios "
                                      "and charts (fetches it first if needed)")
    xl.add_argument("query", help="ticker, LEI, ISIN or company name")
    xl.add_argument("--out", help="output file (default: exports/<ticker or name>.xlsx)")
    xl.add_argument("--years", type=int, default=10, help="most recent N fiscal years")
    xl.add_argument("--refresh", action="store_true", help="fetch the latest data first")
    xl.add_argument("--offline", action="store_true", help="use only data/raw/ when fetching")
    xl.add_argument("--prices", help="CSV of share prices: fiscal_year (or 'latest'), price, "
                                     "currency, source, retrieved[, fx_rate] (default: "
                                     "prices/<ticker or name>.csv, created as a template "
                                     "if missing)")
    xl.set_defaults(func=cmd_excel)

    pr = sub.add_parser("prices", help="fill the prices file with closing prices from EODHD "
                                       "(EODHD_API_KEY in .env; prices entered by hand are kept)")
    pr.add_argument("query", help="ticker, LEI, ISIN or company name")
    pr.add_argument("--symbol", help="EODHD symbol to use, e.g. KNEBV.HE (default: looked up)")
    pr.add_argument("--currency", help="trading currency of --symbol, if not a Helsinki "
                                       "(.HE) or US (.US) listing, e.g. DKK")
    pr.add_argument("--years", type=int, default=10, help="most recent N fiscal years")
    pr.add_argument("--prices", help="prices file (default: prices/<ticker or name>.csv)")
    pr.add_argument("--offline", action="store_true",
                    help="use only data/raw/ if the company must be fetched first")
    pr.set_defaults(func=cmd_prices)

    upd = sub.add_parser("update-tickers", help="download SEC's ticker -> CIK list")
    upd.set_defaults(func=cmd_update_tickers)

    args = parser.parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
