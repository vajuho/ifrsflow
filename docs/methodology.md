# Methodology

How ifrsflow chooses, checks and combines figures. For installing and using it, see the
[README](../README.md).

- [Which figures are used](#which-figures-are-used)
- [Debt and net debt](#debt-and-net-debt)
- [Per-share figures and splits](#per-share-figures-and-splits)
- [Share prices](#share-prices)
- [Checks](#checks)
- [The database](#the-database)
- [Known limits](#known-limits)

## Which figures are used

**Reports.** From SEC: 10-K, 20-F and 40-F, with amendments. From Europe: annual reports in
the ESEF format. Interim reports are left out, also when they show a full year among their
comparatives. filings.xbrl.org can list a report under the wrong year, so the year is read
from the report itself.

**Tags.** XBRL gives each reported number a tag, such as `ifrs-full:Revenue`. Several tags
can mean the same item, so each item has a list of tags in order of preference (`ITEMS` in
[normalize.py](../src/ifrsflow/normalize.py)), and the first one the report uses is taken.
Segment and other breakdowns are ignored.

**Periods.** Income and cash flow figures must cover 350–380 days, which lets in 52- and
53-week years and leaves out quarters. Balance sheet figures must be from a fiscal year end.
A fiscal year is named after the calendar year it ends in; one ending on January 1–7 belongs
to the year before.

**Restatements.** Every report is stored as its own version. The workbook uses the most
recent annual report that shows a year, so restated figures replace the original ones. A
company usually corrects only one or two earlier years. Johnson & Johnson, for example,
lowered its 2021 revenue by 16% after separating its consumer business, but not its 2020
revenue, so growth from 2020 to 2021 means little. Changes of more than 2% are noted on the
Ratios and Sources sheets.
Per-share figures, share counts and debt are exceptions, explained below.

**Filled-in values.** Only when they follow from other reported figures, always with a note
on the Sources sheet:

- *Gross profit* = revenue − cost of revenue, for companies using US GAAP. IFRS companies
  with a comparable figure report it themselves.
- *Total liabilities* = total liabilities and equity − equity.
- *Equity of owners of the parent* = total equity − non-controlling interests, or the other
  way round, if only one is tagged.
- *Share count* = net income / diluted EPS, if no count is tagged. This is the
  year's average, so market cap is somewhat off if shares were bought back or issued during
  the year (Ahold Delhaize 2025: about 2%). EPS is rounded to the cent, which adds an error
  of several per cent when EPS is small.
- *Interest expense* = all finance costs, if interest is not tagged separately. They can
  include exchange losses. Companies also differ in whether interest on leases is included,
  so compare interest coverage between companies with care.

**EBITDA** = operating income + depreciation and amortisation. Some companies, such as Equinor,
Neste and Novo Nordisk, tag only a figure that includes write-downs. The Sources sheet says so
when that is the case.

**Blank ratios.** A ratio is blank if an input is missing, or if it would divide by zero or
by a negative number: a P/E of a loss or a return on negative equity means nothing. The
"Missing inputs" row on the Valuation sheet says what is missing.

## Debt and net debt

Companies tag debt in very different ways, so this is the hardest figure to get right. The
rules are in [debt.py](../src/ifrsflow/debt.py):

- **Interest-bearing debt** = borrowings + lease liabilities, all from one annual report.
  Its parts are listed under it on the Balance sheet. For US companies operating leases
  are not included, and finance leases only if the company counts them in the debt it tags;
  the Sources sheet notes the amount otherwise.
- If a company tags no borrowings, its financial liabilities are used instead. KONE reports
  its loans that way.
- SEC filings can tag a total twice, exactly in the balance sheet and rounded in the notes
  ("$2.6 billion"). The exact figure is used.
- **The total is left blank** when part of it seems to be missing: when debt worth more than
  5% of the total has a tag the program does not know, when only bonds are tagged, when
  leases appear to be hidden in other liabilities, or when long-term debt is tagged in other
  years but not in this one.

**Net debt** = interest-bearing debt − cash. **Adjusted net debt** also adds a net pension
deficit and subtracts current deposits, loan receivables and investments, as KONE does. The
adjustments are read from IFRS tags only, so for companies using US GAAP both are the same.
EV uses plain net debt.

Totals compared with the companies' own reports (millions):

| Company, year | ifrsflow | Published | |
|---|---:|---:|---|
| H&M 2025, SEK | 77,547 | 77,936 | published figure includes pensions of 389 |
| Kesko 2025, EUR | 3,572.7 | 3,572.6 | |
| Johnson & Johnson 2025, USD | 47,933 | 47,933 | |
| Coca-Cola 2024, USD | 44,522 | 44,522 | |
| KONE 2024, EUR, adjusted net debt | −827.0 | −831.2 | a loan receivable of 4.4 is not tagged |

## Per-share figures and splits

EPS, dividend per share and the share count are taken as first reported, in each year's own
report. That way they match the share price of that time.

If the next report shows the same year's EPS divided by 2, 3, 4, 10 or another usual split
ratio, a share split is assumed, and EPS growth is calculated on the same basis for all
years.

## Share prices

Prices are read from `prices/<ticker>.csv` for US companies and `prices/<name>.csv` for
others.

| Column | |
|---|---|
| `fiscal_year` | A year, or `latest` |
| `price` | The closing price as traded on the fiscal year end, not adjusted for later splits. If the shares were split between the year end and the annual report, divide it by the split ratio |
| `currency` | For example EUR. `GBX` or `GBp` means pence and is converted to pounds |
| `source`, `retrieved` | Where the price is from, and its date |
| `fx_rate` | Needed if the price is in another currency than the report: the value of one unit of the price currency in the report's currency |
| `split_since_report` | On the `latest` row: 4 if the shares were split 4-for-1 after the last annual report |

A file saved by Excel with Finnish settings (semicolons, decimal commas, dates such as
31.12.2025) works too.

### From EODHD

Get a free key at [eodhd.com](https://eodhd.com), add it to `.env` as
`EODHD_API_KEY`, and run `ifrsflow fetch COMPANY`. It fills the prices file. Each company takes
two calls, and one more if it is looked up by ISIN. The free plan has 20 calls a day and about
one year of prices, so older years usually have to be typed in.

- A price whose source is not EODHD counts as yours and is never changed. If you correct a
  price that came from EODHD, change its source too.
- US companies are looked up by ticker. Companies in Finland, Sweden, Denmark and Norway are
  looked up by name on their home exchange with OpenFIGI. For others, or when there are
  several share classes, give the listing: `--symbol VOLV-B.ST`, and `--currency` if the
  program asks for it.
- The US ticker of a foreign company is refused, because it is usually an ADR, which can
  stand for more or less than one share.
- A year is left blank if the shares were split between the year end and the report.

## Checks

`ifrsflow fetch` prints how many checks passed. A failed check is a warning about the
report's data; the figures are stored anyway.

- Assets equal liabilities plus equity.
- Gross profit equals revenue minus cost of revenue.
- Total assets are not 100 times larger or smaller than in the company's other years, which
  would mean a wrong unit.
- Dividend per share is not over 100 times EPS. Such a value is left out of the workbook.
- Capital expenditure is a positive number.
- Revenue and total assets are present.

## The database

DuckDB file `data/processed/ifrsflow.duckdb`:

| Table or view | Contents |
|---|---|
| `companies`, `filings`, `financials` | The figures of every report, including prior-year comparatives |
| `validation_results` | Result of each check |
| `financials_versions` | `financials` with the report's details; `is_comparative` marks prior-year figures |
| `financials_latest` | The most recently reported value of each figure |
| `financials_as_of(DATE '2024-01-01')` | The same, using only reports filed by that date |

Only one program at a time can have it open. `ifrsflow --db other.duckdb show KONE` uses
another file.

Untouched downloads are kept in `data/raw/`. After a program update, `ifrsflow fetch
--offline COMPANY` rebuilds a stored company from them.

## Known limits

- Some reports have no publication date on filings.xbrl.org. The date they were added there
  is used, which can be much later, so `--as-of` may miss them.
- Dividend per share is often not tagged by IFRS companies (KONE, Novo Nordisk), which
  leaves the dividend yield blank.
- Revenue is what the company tags as revenue. Equinor puts the tag on "total revenues and
  other income", which is 1% more than its revenues.
- Only headline cash flow items are included: operating cash flow, capital expenditure,
  dividends and share buybacks.
- If a company stops tagging an item, it is blank from then on. Apple has not tagged
  interest expense since 2023, so its later ROI and interest coverage are blank.
- If the reporting currency has changed, only the years in the latest currency are shown.
- After a company reorganisation SEC's ticker can point to a new company with no annual
  reports yet, as with ExxonMobil in 2026.
- GLEIF does not know every ISIN. Use the name or LEI if one is not found.
- Transition reports (10-KT), which cover less than a year, are not used.
