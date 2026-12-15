# ifrsflow

Loads annual-report financials of US and European listed companies into
DuckDB: income statement and balance sheet, normalized to a fixed set of items,
versioned per filing and validated.

```
resolve company -> pick source -> fetch raw -> normalize -> store -> validate
```

Sources: SEC EDGAR (US filers, plus foreign filers' 20-F/40-F) and ESEF
(European IFRS reports, via filings.xbrl.org).

## Setup
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # fill in SEC_USER_AGENT (your name + email; SEC requires it)
pytest
```

## Usage
```bash
ifrsflow fetch AAPL MSFT                  # SEC ticker
ifrsflow fetch 549300A0JPRWG1KI7U06       # LEI -> ESEF (Nokia)
ifrsflow fetch FI0009000681 "KONE"        # ISIN (via GLEIF) or company name
ifrsflow fetch --file companies.txt       # one query per line
ifrsflow fetch --offline AAPL             # re-normalize from data/raw/
ifrsflow show AAPL                        # latest figures, millions
ifrsflow show AAPL --as-of 2020-01-01     # only what had been filed by that date
ifrsflow excel AAPL                       # Excel workbook -> exports/AAPL.xlsx
ifrsflow update-tickers                   # refresh SEC's ticker -> CIK list
```

Tables and views in `data/processed/ifrsflow.duckdb`:

| object | what |
|---|---|
| `companies`, `filings`, `financials` | every filing's own figures, including restated comparatives |
| `validation_results` | pass/fail/skip per filing, period and check |
| `financials_versions` | financials joined with filing metadata; `is_comparative` marks prior-year figures |
| `financials_latest` | most recently filed value per company, period and item |
| `financials_as_of(DATE 'YYYY-MM-DD')` | point-in-time: latest value filed on or before the date |

### Excel export
`ifrsflow excel <company>` fetches the company if it is not stored yet (`--refresh` to
update it) and writes one workbook with the last 10 years (`--years N`) to
`exports/<ticker or name>.xlsx` (`--out PATH`):

| sheet | contents |
|---|---|
| Summary | company card, key figures, latest valuation, and charts: pies of assets, funding and where revenue went (left out when operating income is not reported); revenue and net income; margins and equity ratio; P/E and EV/EBITDA |
| Income statement, Balance sheet, Cash flow | millions, years in columns, English and Finnish labels. EBITDA, gross profit (when not reported), interest-bearing debt and free cash flow are formulas |
| Ratios | profitability (incl. EBITDA margin, ROI), liquidity (current and quick ratio), leverage (equity ratio, velkaantumisaste, net gearing) and growth |
| Valuation | market cap, EV, P/E, P/B, P/S, EV/EBITDA, EV/EBIT, yields, payout, cash conversion, interest coverage, EPS growth, 5-year EPS CAGR and PEG, per year plus a Latest column |
| Ratio definitions | every formula in words, in English and Finnish, with what it tells |
| Market data | share price inputs (blue cells), currency, source, retrieval date, FX rate and a split since the last report |
| Sources | XBRL tag, filing and filing date behind every number |

Every derived number is a live formula, stored with its result so file previews show
numbers too. A value whose inputs are missing is left blank.

Share prices are not in XBRL, so valuation stays blank until you enter prices on the
Market data sheet or pass a CSV with `--prices prices.csv`:

```
fiscal_year,price,currency,source,retrieved,fx_rate
2025,123.45,USD,<where the price came from>,2025-12-01,
latest,123.45,EUR,<where the price came from>,2026-12-14,1.05
```

(Placeholder numbers: use real prices from a source you can name.) Semicolon-separated
files with decimal commas, as Finnish Excel saves them, work too.

- Use the closing price as traded on that day, not a split-adjusted history, so it matches
  the per-share figures as first reported.
- A price in another currency than the statements needs `fx_rate` (one unit of the price
  currency in the statement currency).
- If the shares were split after the last annual report, add a `split_since_report`
  column and put the split (e.g. `10` for 10:1) on the `latest` row.

Per-share figures (EPS, dividend per share) and the diluted share count are shown as first
reported in each year's own report, so they match that year's share price. A share-split
factor row on the Cash flow sheet puts them on today's share basis for the growth rates.

## Design notes
- Raw responses are stored untouched in `data/raw/`, so normalization can be re-run without refetching (`--offline`). Resolving an LEI, ISIN or name still queries GLEIF / filings.xbrl.org; tickers resolve offline.
- Each source implements the `Source` protocol (`sources/base.py`) and is registered in `sources/__init__.py`; its payload format also needs a branch in `normalize.normalize`.
- Re-running a fetch replaces the company's stored figures, so nothing is duplicated and items that are no longer produced (e.g. after editing `ITEMS`) disappear.
- Every filing keeps `filed_date` to avoid look-ahead bias. For ESEF it is the publication date, or else the date filings.xbrl.org added the filing, which is never earlier than the real one.
- `company_id` is `cik:<CIK>` for SEC filers and `lei:<LEI>` otherwise. A company that files with both (e.g. Nokia: ticker `NOK` and its LEI) is stored separately for each source.
- Contact details from `SEC_USER_AGENT` go only to SEC hosts. Other APIs see a generic client name.

## Normalization rules
- Only annual reports: 10-K, 10-KT, 20-F, 40-F and their amendments, and ESEF annual reports. filings.xbrl.org also lists interim reports; a report with no full-year period is skipped.
- Flow items (income and cash flow statements, per-share figures) must cover 350-380 days. This accepts 52/53-week years and drops the quarters some 10-Ks include.
- Balance items are kept only at fiscal year-ends that appear in the same filing.
- Several tags map to one item (`ITEMS` in `normalize.py`): the first tag in the list that the filing reports wins. The tag used is stored in `financials.source_tag`.
- `fiscal_year` is the calendar year the period ends in. Years ending January 1-7 count as the previous year (53-week calendars).
- `total_equity` includes non-controlling interests (so A = L + E holds). `equity_parent` excludes them. `net_income` is attributable to the parent, falling back to total profit when the split is not reported.
- Dimensional (segment/breakdown) facts are ignored.
- Validation also flags a year whose total assets are 100x off the company's median, the sign of a filing tagged in the wrong units.

## Known limitations
- ESEF filers often tag line items with company-specific extension concepts, which are not mapped, so some items can be missing (validation flags missing revenue/total assets).
- Banks and insurers lack items such as cost of revenue and current assets.
- When a filer reports no total liabilities, the balance sheet check can only compare assets with the liabilities-and-equity total and is recorded as a skip.
- Tickers map to the CIK in SEC's current ticker file. After a holding-company reorganization that can be a new CIK with no annual reports yet; `fetch` then reports no figures.
- ESEF coverage starts with financial years 2020/2021, and not every company is on filings.xbrl.org (e.g. SAP and Siemens are not). SEC filers among them can be fetched by ticker instead.
- One ESEF filing is kept per period: the earliest-filed language version. Without a publication date its `filed_date` is when filings.xbrl.org added it, which can be years late, so point-in-time queries may miss it.
- Interim ESEF reports are downloaded (filings.xbrl.org does not mark them) and then skipped.
- GLEIF's ISIN -> LEI mapping is incomplete. Prefer an LEI or name when an ISIN lookup fails.
- The cash flow sheet holds only the headline items (operating cash flow, capex, dividends, buybacks).
- Some companies leave items untagged: Microsoft reports no depreciation and amortisation tag (no EBITDA), and Nokia and Novo Nordisk report no diluted share count (no market cap). Depreciation falls back to tags that cover depreciation only (Nokia) or include impairments (Novo Nordisk); the tag used is on the Sources sheet.
- Per-share figures are as first reported but net income is the latest restated figure, so EPS × shares can differ from net income after a restatement (Microsoft FY2017, ASC 606). For banks the gap is preferred dividends.
- A company that stops tagging an item leaves it blank; e.g. Apple has not tagged interest expense since FY2023, so its ROI and interest coverage are blank for later years.
