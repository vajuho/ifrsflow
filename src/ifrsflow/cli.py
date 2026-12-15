from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

import requests

from ifrsflow.excel import PriceFileError, export_company, write_price_template
from ifrsflow.http import ConfigError
from ifrsflow.models import Company
from ifrsflow.pipeline import ensure_ticker_map, ingest
from ifrsflow.resolver import CompanyNotFoundError, download_ticker_file, resolve
from ifrsflow.storage import DEFAULT_DB, init_db

# Errors that skip one company in a batch instead of aborting the run.
EXPECTED_ERRORS = (CompanyNotFoundError, LookupError, FileNotFoundError, ConfigError,
                   PriceFileError, requests.RequestException)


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


def cmd_excel(args) -> int:
    con = init_db(args.db)
    try:
        company = resolve(args.query, ensure_ticker_map(offline=args.offline))
        stored = con.execute("SELECT * FROM companies WHERE company_id = ?",
                             [company.company_id]).fetchone()
        if stored is None or args.refresh:
            company = ingest(args.query, con, offline=args.offline).company
        else:
            company = Company(*stored)
        name = company.ticker or re.sub(r"[^A-Za-z0-9]+", "_", company.name).strip("_")
        prices = Path(args.prices) if args.prices else Path("prices") / f"{name}.csv"
        if not prices.exists() and not args.prices:
            write_price_template(con, company, prices, years=args.years)
            print(f"wrote {prices}: fill in the share prices (closing price on each fiscal "
                  "year end, and a latest one), then run this again")
        path = export_company(con, company, Path(args.out or f"exports/{name}.xlsx"),
                              years=args.years, prices_csv=prices)
    except EXPECTED_ERRORS as exc:
        sys.exit(f"error: {exc}")
    print(f"saved {path}" + (f" (prices from {prices})" if prices.exists() else ""))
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

    upd = sub.add_parser("update-tickers", help="download SEC's ticker -> CIK list")
    upd.set_defaults(func=cmd_update_tickers)

    args = parser.parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
