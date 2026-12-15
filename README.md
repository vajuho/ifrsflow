# ifrsflow

ifrsflow loads the annual financial statements of US and European listed companies
into DuckDB. It fetches XBRL filings, maps them to a fixed set of income statement,
balance sheet and cash flow items, keeps every filing as its own version and runs
validation checks on the result. Any stored company can be exported to an Excel
workbook with ratios and valuation multiples.

```
resolve company -> pick source -> fetch raw -> normalize -> store -> validate
```

Data sources:

- **SEC EDGAR**: US filers (10-K) and foreign private issuers (20-F, 40-F).
- **ESEF**: European IFRS annual reports, via [filings.xbrl.org](https://filings.xbrl.org).

## Requirements

- Python 3.10 or later
- A `SEC_USER_AGENT` value with your name and email address. SEC requires one for
  all EDGAR requests.

## Installation

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env    # then set SEC_USER_AGENT
pytest
```

## Usage

```bash
ifrsflow fetch AAPL MSFT                  # SEC ticker
ifrsflow fetch 549300A0JPRWG1KI7U06       # LEI, fetched from ESEF (Nokia)
ifrsflow fetch FI0009000681 "KONE"        # ISIN (resolved via GLEIF) or company name
ifrsflow fetch --file companies.txt       # one query per line, # for comments
ifrsflow fetch --offline AAPL             # re-normalize from data/raw/ without downloading
ifrsflow show AAPL                        # latest figures, in millions
ifrsflow show AAPL --as-of 2020-01-01     # only figures filed on or before that date
ifrsflow excel AAPL                       # write exports/AAPL.xlsx
ifrsflow prices AAPL                      # fill prices/AAPL.csv from EODHD (needs EODHD_API_KEY)
ifrsflow prices KONE --symbol KNEBV.HE    # the same with the listing given
ifrsflow update-tickers                   # refresh SEC's ticker-to-CIK list
```

To use a database other than `data/processed/ifrsflow.duckdb`, pass `--db PATH`
before the command, e.g. `ifrsflow --db other.duckdb show AAPL`.

## Database

| Table or view | Contents |
|---|---|
| `companies`, `filings`, `financials` | The figures of every filing, including restated comparatives |
| `validation_results` | Pass, fail or skip per filing, period and check |
| `financials_versions` | `financials` joined with filing metadata; `is_comparative` marks prior-year figures |
| `financials_latest` | The most recently filed value per company, period and item |
| `financials_as_of(DATE 'YYYY-MM-DD')` | Point-in-time view: the latest value filed on or before the date |

## Excel export

`ifrsflow excel <company>` fetches the company if it is not yet stored and writes a
workbook covering the last 10 fiscal years.

| Option | Effect |
|---|---|
| `--years N` | Number of fiscal years to include (default 10) |
| `--out PATH` | Output file (default `exports/<ticker or name>.xlsx`) |
| `--refresh` | Fetch the latest filings before exporting |
| `--offline` | Use only stored raw data when fetching |
| `--prices FILE` | Share prices for the valuation sheets (default `prices/<ticker or name>.csv`, see below) |

The workbook contains these sheets:

| Sheet | Contents |
|---|---|
| Summary | Company details, key figures (including net gearing), latest valuation with diluted EPS, and charts: asset and funding composition, revenue allocation (omitted when operating income is not reported), revenue and net income, margins and equity ratio, P/E and EV/EBITDA |
| Income statement, Balance sheet, Cash flow | Figures in millions with fiscal years as columns. EBITDA, gross profit (when not reported), interest-bearing debt and free cash flow are calculated |
| Ratios | Profitability (including EBITDA margin and ROI), liquidity (current and quick ratio), leverage (equity ratio, debt ratio, liabilities-to-equity, net gearing) and growth |
| Valuation | Market cap, EV, P/E, P/B, P/S, EV/EBITDA, EV/EBIT, earnings, dividend, free cash flow and shareholder yields, payout ratio, cash conversion, interest coverage, EPS growth, 5-year EPS CAGR and PEG, per year and for the latest price |
| Ratio definitions | The formula and interpretation of each ratio |
| Market data | Share price inputs (blue cells), currency, source, retrieval date, FX rate and any share split since the last report |
| Sources | The XBRL tag, filing and filing date behind each reported figure |

Line items and ratio definitions are labelled in both English and Finnish.

Every derived value is an Excel formula, saved together with its computed result so
that file previews also show the numbers. A value whose inputs are missing is left
blank. The last row of the Valuation sheet, "Missing inputs", says per column what is
blank and which ratios it affects: no share price for that year, no FX rate, no diluted
EPS (or EPS ≤ 0), no share count, no interest-bearing debt or cash, no EBITDA (and
which part), no dividend per share, no equity or free cash flow. It is a formula over
the same cells, so it updates when a price is typed into the workbook. When a filing
tags its borrowings only with its own extension concepts (Neste), or tags only part of
them (Volvo: bonds issued, but not its other loans), the note names the tag; such
amounts are never counted as debt, because a partial sum would mislead. The Summary repeats the note for the
latest price, and `ifrsflow excel` prints it.

### Share prices

XBRL filings do not contain share prices, so the valuation figures stay blank until
prices are entered on the Market data sheet or in a prices file.

The first `ifrsflow excel` run for a company writes `prices/<ticker or name>.csv`: one
row per fiscal year with its year-end date, plus a `latest` row, with the price left
empty. Fill in the closing prices and run the export again. Every later export reads
the same file, so the prices survive a `--refresh`; prices typed into the workbook
itself are lost when it is exported again. The file starts with a `sep=,` line so that
Excel opens it in columns in any locale. `--prices FILE` reads another file instead.

```csv
fiscal_year,fiscal_year_end,price,currency,source,retrieved,fx_rate
2025,2025-12-31,123.45,USD,Nasdaq closing price,2025-12-01,
latest,,123.45,EUR,Nasdaq Helsinki closing price,2026-12-14,1.05
```

The values above only illustrate the format.

#### Prices from EODHD

`ifrsflow prices <company>` fills the prices file from
[EOD Historical Data](https://eodhd.com) with the closing price as traded (EODHD's
`close`, not the split- and dividend-adjusted `adjusted_close`) on each fiscal year
end, or the last trading day before it, and the latest close. Set `EODHD_API_KEY` in
`.env` (see `.env.example`). EODHD's terms allow personal use only and forbid
redistributing the data, so keep the prices files and `data/raw/eodhd/` to yourself.

- Rows with a price that did not come from EODHD were entered by hand and are never
  changed. Rows from an earlier run are refreshed. To keep your own value in a row
  filled by EODHD, change its `source`.
- A year the API returns no close for stays blank; nothing is estimated. The free plan
  covers about one year of history, so older years need prices entered by hand.
- Splits come from EODHD's splits endpoint. A split after the latest annual report is
  written to `split_since_report` on the `latest` row. A fiscal year with a split
  between its year end and the filing of its annual report is left blank, because the
  report's per-share figures are already on the new share basis.
- Each run makes two calls (closes and splits), three if the ticker has to be looked
  up. The free plan allows 20 a day; calls are counted per day in
  `data/raw/eodhd/usage.json` and refused over the limit.
- The listing: the SEC ticker on the US exchange for US filers reporting in USD (a
  foreign filer's SEC ticker is usually an ADR and is refused). For other companies,
  the ISIN through EODHD's search, or, without an ISIN, the company name on the home
  exchange through [OpenFIGI](https://www.openfigi.com/api) (free, no key). Mapped
  home exchanges, each checked against both services: Helsinki (`.HE`, EUR),
  Stockholm (`.ST`, SEK), Copenhagen (`.CO`, DKK) and Oslo (`.OL`, NOK). OpenFIGI
  writes share-class tickers without a hyphen (`NOVOB`); EODHD writes them `NOVO-B.CO`
  in Stockholm and Copenhagen and `KNEBV.HE` in Helsinki. For a share class in Oslo, or
  any other country, pass `--symbol` in EODHD format, with `--currency` outside these
  exchanges (e.g. `--symbol NESTE.HE`, `--symbol XYZ.PA --currency EUR`). The symbol found is stored as the company's ticker and shown on the
  Summary; the export file names then follow it (`prices/KNEBV.HE.csv`), but a prices
  file named after the company is still used if it exists.
- Several share classes: when the name search finds more than one listing (Volvo:
  VOLVA, VOLVB and Volvo Cars' VOLCARB; Carlsberg: CARLA and CARLB), the command stops
  and asks for `--symbol`, because the choice is yours. Use a class whose price matches
  the per-share figures: the filing's EPS is per share of all classes together when
  they share profits equally, so use the most-traded listed class (check the
  exchange's turnover statistics) with the total share count. When only one class is
  listed (KONE's B share, Novo Nordisk's B share), that one is found automatically and
  the unlisted class is valued at its price, as KONE does itself. `fiscal_year_end` is for reference and
is not read. Semicolon-separated files with decimal commas, as saved by Excel in a
Finnish locale, are also accepted.

- Use the closing price as traded on that date, not a split-adjusted price history,
  so that it matches the per-share figures as originally reported.
- If the price currency differs from the reporting currency, set `fx_rate` to the
  value of one unit of the price currency in the reporting currency.
- If the shares have been split since the last annual report, add a
  `split_since_report` column and enter the split ratio on the `latest` row
  (for example `10` for a 10-for-1 split).

Per-share figures (EPS, dividend per share) and the diluted share count are shown as
first reported in each year's own filing, so they match that year's share price. A
share-split factor row on the Cash flow sheet restates them on the current share
basis for the growth calculations. When a filing does not tag the diluted share count,
it is calculated as net income / diluted EPS, which is accurate to the rounding of EPS
(a note on the Sources sheet lists those years).

Market cap is the share price times the shares outstanding (excluding treasury shares)
from the annual report's cover page, the way companies calculate it themselves. US
filers report this count a few weeks after the year end. Where it is not reported, as
for most ESEF filers, the diluted share count is used instead; it is an average over the
year, so after large buybacks it overstates the year-end count (Apple FY2020: 17,528
million diluted against 17,002 million outstanding, 3%). For KONE it gives a market cap
0.1% below the company's own figure.

## Design

- Raw API responses are stored unchanged in `data/raw/`, so normalization can be
  re-run without downloading again (`--offline`). Tickers resolve offline; LEI, ISIN
  and name lookups still query GLEIF and filings.xbrl.org.
- Each source implements the `Source` protocol in `sources/base.py` and is registered
  in `sources/__init__.py`. Its payload format also needs a branch in
  `normalize.normalize`.
- Fetching a company again replaces its stored figures. Nothing is duplicated, and
  items or filings that are no longer produced (for example after editing `ITEMS`) are
  removed.
- Each filing records its `filed_date` so that queries can avoid look-ahead bias. For
  ESEF this is the publication date or, if missing, the date filings.xbrl.org added
  the filing, which is never earlier than the actual date.
- `company_id` is `cik:<CIK>` for SEC filers and `lei:<LEI>` for others. A company
  that files with both (such as Nokia, ticker `NOK`) is stored once per source.
- The contact details in `SEC_USER_AGENT` are sent only to SEC hosts. Other APIs
  receive a generic client name.

## Normalization rules

- Only annual reports are used: 10-K, 10-KT, 20-F, 40-F and their amendments, and
  ESEF annual reports. filings.xbrl.org also lists interim reports; any report
  without a full-year period is skipped.
- Flow items (income statement, cash flow and per-share figures) must cover 350 to 380
  days. This accepts 52/53-week years and excludes quarterly figures included in
  some 10-Ks.
- Balance sheet items are kept only for fiscal year-ends that appear in the same
  filing.
- Several XBRL tags can map to one item (`ITEMS` in `normalize.py`). The first tag in
  the list that the filing reports is used, and it is stored in
  `financials.source_tag`.
- `fiscal_year` is the calendar year in which the period ends. Periods ending
  January 1–7 belong to the previous year (53-week calendars).
- `total_equity` includes non-controlling interests, so that assets equal liabilities
  plus equity. `equity_parent` excludes them. `net_income` is the profit attributable
  to owners of the parent, or total profit when the split is not reported.
- Dimensional (segment and breakdown) facts are ignored.
- Validation flags any year whose total assets differ from the company's median by more than a
  factor of 100, which usually means the filing was tagged in the wrong unit.

## Known limitations

- ESEF filers often tag line items with company-specific extension concepts, which
  are not mapped, so some items can be missing. Validation flags missing revenue and
  total assets.
- Banks and insurers do not report items such as cost of revenue and current assets.
- Some ESEF filers (KONE, for example) tag their loans only as financial liabilities.
  In a year when a company tags no non-current (or current) borrowings, the
  non-current (or current) financial liabilities are counted as interest-bearing debt
  instead, and are listed under it on the Balance sheet. They can include items such as
  derivative liabilities. Checked: KONE's financial liabilities equal its loans
  (including leases) in its own net debt; Nokia's other current financial liabilities
  (derivatives) are ignored because Nokia tags its current borrowings. Neste tags its
  borrowings only with its own extension tags, so its debt and net debt are blank.
- Net debt = interest-bearing debt + net pension deficit (defined-benefit liabilities −
  assets, if positive) − cash − current deposits, loan receivables and investments,
  following how IFRS filers such as KONE report it. The pension and deposit items are
  read from ifrs-full tags only, so for US filers net debt is debt − cash (Apple's own
  "net cash" also counts its marketable securities). A net pension surplus (Nokia) is
  not subtracted. Deposits fall back to the broader "other current financial assets"
  tag (KONE) and then to "current financial assets" (Equinor's current financial
  investments); the Sources sheet shows the tag used. Companies that leave pensions out
  of their own net debt (Equinor, Nokia) report less than the workbook when they have
  a pension deficit: Equinor 2025, 11,888 against 13,857 here (pension deficit 1,969). Items a
  filing does not tag are missing: KONE's non-current loans receivable (EUR 4.4
  million in 2024) are not tagged, so its net debt is EUR 4.2 million above the
  reported -831.2.
- When a filer reports no total liabilities, the balance sheet check can only compare
  total assets with total liabilities and equity, and it is recorded as a skip.
- Tickers map to the CIK in SEC's current ticker file. After a holding-company
  reorganization this can be a new CIK with no annual reports yet, in which case
  `fetch` returns no figures.
- ESEF coverage starts with financial years 2020/2021, and not every company is on
  filings.xbrl.org (SAP and Siemens, for example, are not). Companies that also file
  with the SEC can be fetched by ticker instead.
- Only one ESEF filing is kept per period: the earliest-filed language version. When
  it has no publication date, its `filed_date` is the date filings.xbrl.org added it,
  which can be years late, so point-in-time queries may miss it.
- filings.xbrl.org does not mark interim ESEF reports, so they are downloaded before
  being skipped.
- GLEIF's ISIN-to-LEI mapping is incomplete. If an ISIN lookup fails, use the LEI or
  the company name.
- The Cash flow sheet contains only headline items: operating cash flow, capital
  expenditure, dividends and share buybacks.
- Some companies leave items untagged. Microsoft reports no depreciation and
  amortisation tag, so EBITDA is unavailable; Nokia and Novo Nordisk report no
  diluted share count, so market cap is unavailable. Depreciation falls back to tags
  that cover depreciation only (Nokia) or include impairments (Novo Nordisk); the tag
  used is shown on the Sources sheet.
- Per-share figures are as first reported, while net income is the latest restated
  value, so EPS multiplied by shares can differ from net income after a restatement
  (Microsoft FY2017, ASC 606). For banks the difference is preferred dividends.
- When a company stops tagging an item, it is left blank. Apple, for example, has not
  tagged interest expense since FY2023, so its ROI and interest coverage are blank
  for later years.
