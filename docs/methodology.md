# Methodology

How ifrsflow chooses, checks and combines figures. For installing and using it, see the
[README](../README.md).

- [Which figures are used](#which-figures-are-used)
- [The last twelve months](#the-last-twelve-months)
- [Debt and net debt](#debt-and-net-debt)
- [Per-share figures and splits](#per-share-figures-and-splits)
- [Share prices](#share-prices)
- [Fair value estimates](#fair-value-estimates)
- [Trends and red flags](#trends-and-red-flags)
- [Checks](#checks)
- [The database](#the-database)
- [Known limits](#known-limits)

## Which figures are used

**Reports.** From SEC: 10-K, 20-F and 40-F, with amendments. From Europe: annual reports in the
ESEF format. Interim reports are used only for [the last twelve months](#the-last-twelve-months).

**Tags.** XBRL gives each number a tag, such as `ifrs-full:Revenue`. Each item has a list of tags
in order of preference ([tags.py](../src/ifrsflow/tags.py)), and the first one the report uses is
taken. Segment and other breakdowns are ignored.

**Periods.** Income and cash flow figures must cover 350–380 days. A fiscal year is named after the
calendar year it ends in; one ending on January 1–7 belongs to the year before.

**Restatements.** The workbook uses the newest annual report that shows a year. Companies usually
restate only one or two earlier years, so changes of more than 2% are noted on the Ratios and
Sources sheets. Per-share figures, share counts and debt are exceptions, explained below.

**Calculated when not tagged**, with a note on the Sources sheet:

- *Gross profit* = revenue − cost of revenue (US GAAP only, not oil and gas companies)
- *Total liabilities* = total liabilities and equity − equity − temporary equity
- *Equity of owners of the parent* = total equity − non-controlling interests, or the other way
  round
- *Share count* = net income / diluted EPS, which is the year's average
- *Interest expense* = all finance costs, which can include exchange losses
- *Revenue of a bank* = net interest income + other income

**EBITDA** = operating income + depreciation and amortisation. It is blank if only a part of these
is tagged. Some companies tag only a figure that includes write-downs; the Sources sheet says so.

**Capital expenditure** is purchases of property, plant and equipment. Intangible assets are
included only if the company reports both on one line (Kesko, Nokia). Exploration assets that an
oil company buys are added.

**Operating income** is blank if it does not fit profit before tax, interest and other income.
Honeywell, for example, tags the profit of its segments that way.

**EPS and dividend per share** are compared with net income and dividends paid per average share.
Pence tagged as pounds are corrected, with a note. A figure that does not fit otherwise is replaced
by another one from the reports that does, or left blank. The usual cases are a tagged final
dividend without the interim one (Greggs), and special dividends that are not tagged
(ConocoPhillips). The payout ratio uses the dividends paid.

**Banks, insurers and brokers** have no net debt, EV, free cash flow, Graham value or DCF, because
debt and cash are their business. P/E, P/B, ROE and dividends work. Their debt and cash rows can be
only a part.

**Blank ratios.** A ratio is blank if an input is missing, or if it would divide by zero or a
negative number, such as the P/E of a loss. The Summary and the "Missing inputs" row on the
Valuation sheet say what is missing. "None reported" means that no report shows a dividend.

## The last twelve months

When a US company has filed a quarterly report after its last annual one, the newest figures are
used for the "Latest" valuation, the DCF and the Summary:

> last twelve months (LTM) = last fiscal year − the same months of last year + this year so far

NVIDIA's EPS in December 2026: 4.90 (year to January 2026) − 3.14 (nine months to October 2025) +
7.55 (nine months to October 2026) = 9.31. The Last 12 months sheet shows these parts.

Other companies use the last fiscal year: filings.xbrl.org has no interim reports, and many foreign
companies at the SEC do not tag theirs.

- **Balance sheet and share count** are from the newest quarterly report.
- **The three parts must belong together.** The figure is blank if they have different tags, or if
  the company has restated last year's months but not the full year, as after a spin-off
  (Honeywell).
- **EPS** is net income / average shares when the share count has changed so much that the parts
  cannot be added up.
- **Share splits** after the annual report are taken into account. If the reports do not settle it,
  EPS and dividend per share are blank.
- **Dividends paid** can include a payment too many or too few. If they are over 10% off dividend
  per share × average shares, the ratios use the latter.
- **Dividend yield, newest quarter × 4** is the yield at the current dividend, for companies that
  pay every quarter.

### Warnings on the Summary

**Old data**, counted to the day the workbook is made:

| Shown when | |
|---|---|
| Share price | over 7 days old, without a date, or dated in the future |
| Figures | over 200 days old |
| Reports | last looked for over 7 days ago, never read, or a newer one could not be used |
| Bond yield | over 30 days old, dated in the future, or without a date in the `source` text |

**Other warnings:**

- **A newer report** exists, but its figures are not in SEC's data yet.
- **Profit from outside operations** is over 10% of profit before tax, such as investment gains.
  The Summary gives the P/E without it.
- **Discontinued operations** make up a large part of net income.
- **The dividend was cut**: the newest quarter × 4 is under 75% of the last twelve months'
  dividend.
- **Peak earnings**: EPS is over twice its average of the last five fiscal years, or growth starts
  from an unusually weak year.
- **Fair values far apart**: the highest is over 1.5 times the lowest.
- **A strange price**: P/E is below 0.3, or above 1,000 with a P/B above 50.

## Debt and net debt

Companies tag debt in very different ways. Most of the rules are in [debt.py](../src/ifrsflow/debt.py).

**Interest-bearing debt** = borrowings + lease liabilities, all from one report. Its parts are
listed under it on the Balance sheet.

- **Leases**: all of them for IFRS companies, only finance leases for US companies. Some companies
  already have them in their borrowings, and the other balance sheet lines usually show it. If they
  do not, there is a note.
- **No borrowings tagged**: other financial liabilities are used instead, with a note (KONE).
- **Blank** if over 5% of the debt seems to be missing, or if the amounts contradict each other.

**Net debt** = interest-bearing debt − cash − current securities, deposits and other short-term
investments. EV, the DCF value, net gearing and net debt / EBITDA use it. **Adjusted net debt**,
for IFRS companies, also adds a net pension deficit.

- **Long-term securities** do not count: Apple's own net cash includes about 80 billion of them.
- **Restricted cash and customers' money** are left out of cash when the reports show them.
- **If no current securities are tagged**, they count as zero. Net debt is blank if the company has
  some at other dates and a large part of its current assets is unexplained.

**Preferred stock** is subtracted from equity in P/B and from the DCF value, and added to EV. So is
**redeemable stock**, which US companies report between liabilities and equity, except in P/B.

Totals compared with the companies' own reports (millions):

| Company, year | ifrsflow | Published | |
|---|---:|---:|---|
| H&M 2025, SEK | 77,547 | 77,936 | published figure includes pensions of 389 |
| Kesko 2025, EUR | 3,572.7 | 3,572.6 | |
| Johnson & Johnson 2025, USD | 47,933 | 47,933 | |
| Coca-Cola 2024, USD | 44,522 | 44,522 | |
| Nokian Tyres 2025, EUR, net debt | 664.0 | 664.0 | |
| Novo Nordisk 2025, DKK | 130,958 | 130,958 | |
| KONE 2024, EUR, adjusted net debt | −827.0 | −831.2 | a loan receivable of 4.4 is not tagged |

## Per-share figures and splits

EPS, dividend per share and the share count are taken as first reported, in each year's own report,
so they match the share price of that time. In the last twelve months' columns they are on the
newest report's share basis.

**Shares outstanding** are without the company's own shares. If the reports do not give a usable
count, the average number of shares is used, with a note.

**Splits.** If the next report shows the same year's EPS divided by a usual split ratio, such as 2,
4 or 10, a split is assumed, and growth is calculated on the same basis for all years.

## Share prices

Prices are read from `prices/<ticker>.csv` for US companies and `prices/<name>.csv` for others.

| Column | |
|---|---|
| `fiscal_year` | A year, or `latest` |
| `price` | The closing price as traded on the fiscal year end, not adjusted for later splits. If the shares were split between the year end and the annual report, divide it by the split ratio |
| `currency` | For example EUR. `GBX` or `GBp` means pence and is converted to pounds |
| `source`, `retrieved` | Where the price is from, and its date |
| `fx_rate` | Needed if the price is in another currency than the report: the value of one unit of the price currency in the report's currency |
| `shares_per_adr` | On any row, for the US price of a foreign company: how many shares one ADR stands for (TSMC: 5). The price is divided by it. The reports do not tell this, so the Summary asks for it |
| `split_since_report` | On the `latest` row: 4 if the shares were split 4-for-1 after the newest report used. A split that the report already counts is ignored |

If the shares were split after the last annual report, `retrieved` must be the filing date of the
newest quarterly report or later. Otherwise the price may be from before the split, and the
valuation is blank.

A file saved by Excel with Finnish settings (semicolons, decimal commas, dates such as 31.12.2025)
works too.

### From EODHD

Get a free key at [eodhd.com](https://eodhd.com), add it to `.env` as `EODHD_API_KEY`, and run
`ifrsflow fetch COMPANY`. `ifrsflow excel COMPANY` also fills the prices file, once a day. Each
time takes two or three calls. The free plan has 20 calls a day and about one year of prices, so
older years usually have to be typed in.

- A price whose source is not EODHD counts as yours and is never changed. If you correct a price
  that came from EODHD, change its source too.
- US, Finnish, Swedish, Danish and Norwegian companies are looked up automatically. For others, or
  when there are several share classes, give the listing: `--symbol VOLV-B.ST`, and `--currency` if
  the program asks for it.
- The US ticker of a foreign company is refused, because it is usually an ADR, which can stand for
  more or less than one share.

## Fair value estimates

`assumptions.csv` holds four percentages, used for every company. A blue cell on the DCF sheet can
be changed to try something out, but only the file is kept.

| Assumption | Starting value | |
|---|---:|---|
| `bond_yield` | 6.15 | Moody's Aaa corporate bond yield on 2026-12-29, [FRED series DAAA](https://fred.stlouisfed.org/series/DAAA). Change the value and the date in the file yourself |
| `growth_cap` | 15 | Highest yearly growth used |
| `discount_rate` | 9 | The yearly return wanted; a choice, not a measured figure |
| `long_term_growth` | 2.5 | Growth after year 10; also a choice |

**Growth** is the yearly average growth of EPS over five years, at most the cap.

**Graham value** = diluted EPS × (8.5 + 2 × growth) × 4.4 / bond yield, with growth and yield in
per cent.

**PEG** = P/E / growth, without the cap. It is blank if growth is below 2% a year.

**DCF value.** The newest free cash flow grows at the rate above for five years, and the growth
then slows evenly to the long-term rate in year 10. The value of the years after that is FCF of
year 10 × (1 + long-term growth) / (discount rate − long-term growth). Everything is discounted to
today; net debt, non-controlling interests, preferred and redeemable stock are subtracted; and the
rest is divided by the number of shares.

Simplifications:

- Free cash flow is usually after interest paid, and net debt is subtracted as well. The value is
  therefore too low for companies with a lot of debt.
- It is also too low for companies with many long-term securities, and too high for those that pay
  a lot in shares.
- One unusual year moves the whole result. "DCF value, 3-year average cash flow" starts from the
  average of three fiscal years: if the two are far apart, trust neither much.
- The value is blank if free cash flow is zero or negative, or if net debt is larger than the value
  of the business.

## Trends and red flags

A trend follows the change over five years, or over one if there is no figure that old. It counts
as stable within ±5% for revenue, EPS and free cash flow, ±1 percentage point for the operating
margin, ±2% for the share count, and ±5% of total assets for net debt. "Mixed" means that the last
year points the other way. A warning says so if restated revenue makes the five-year changes not
comparable.

A red flag is raised when:

| Check | Flag |
|---|---|
| Revenue growth | below 0% |
| Operating margin | over 2 percentage points below the average of the three years before |
| Net income | below 0 |
| Free cash flow / net income | below 80%; for a company making a loss, if free cash flow is negative |
| Profit from outside operations | over 10% of profit before tax |
| Net debt / EBITDA | above 3, or net debt with a negative EBITDA |
| Interest coverage | below 3 |
| Current ratio | below 1 |
| Share count | grew over 2%, adjusted for splits |
| Dividends / free cash flow | above 100%, or dividends paid with a negative free cash flow |

The limits are common rules of thumb and do not fit every industry: many healthy retailers have a
current ratio below 1. "No data" means that a figure is missing.

## Checks

`ifrsflow fetch` checks each annual report and prints the result: the balance sheet adds up, gross
profit is revenue minus cost, revenue and total assets are present, and units and signs look right.
The figures are stored even if a check fails.

The workbook leaves a figure blank if it is about 1,000 or 1,000,000 times those of the years next
to it, or if debt is more than all liabilities. The Summary warns if:

- assets differ from liabilities + equity by over 1%
- a part of the debt could be missing, for example because interest is over 12% of it
- the company's own net debt differs by over 15% of the debt (IFRS companies)
- EPS × average shares differs from net income by over 10%, usually because of preferred stock or
  other owners

## The database

DuckDB file `data/processed/ifrsflow.duckdb`:

| Table or view | Contents |
|---|---|
| `companies`, `filings`, `financials` | The figures of every annual report, including prior-year comparatives |
| `ltm_figures` | The parts of the last twelve months' figures, and of the same months one and five years earlier; also current securities at the last fiscal year end, if only a quarterly report has them |
| `updates` | When each company's reports and prices were last downloaded, and why its quarterly figures are not used, if so |
| `validation_results` | Result of each check |
| `financials_versions` | `financials` with the report's details; `is_comparative` marks prior-year figures |
| `financials_latest` | The most recently reported value of each figure |
| `financials_as_of(DATE '2024-01-01')` | The same, using only reports filed by that date |

Only one program at a time can have it open. `ifrsflow --db other.duckdb show KONE` uses another
file.

Downloads are kept in `data/raw/`. After a program update, `ifrsflow fetch --offline COMPANY`
rebuilds a stored company from them.

## Known limits

- **European dividends** per share are often not tagged, which leaves the dividend yield blank.
- **Several share classes**: if EPS and share counts are tagged only by class (Berkshire Hathaway),
  P/E, P/B and market cap are blank. If the classes have different prices, market cap uses the one
  given (Atlas Copco: 3.9% too high).
- **Revenue** is what the company tags as revenue. Equinor's includes other income, which adds 1%.
- **Items no longer tagged** are blank from then on. Apple has not tagged interest expense since
  2023, so its later ROI and interest coverage are blank.
- **A changed reporting currency**: only the years in the latest currency are shown.
- **Reorganised companies** (ExxonMobil, 2026): earlier figures are read from the old company's
  reports, if SEC's filings show which one it was.
- **Publication dates** are missing for some European reports. The date they were added to
  filings.xbrl.org is used, so `--as-of` may miss them.
- **Some ISINs** are not known. Use the name or LEI instead.
- **Transition reports** (10-KT), which cover less than a year, are not used.
