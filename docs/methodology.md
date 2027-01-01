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
ESEF format. The yearly columns use annual reports only. Interim reports (10-Q, and 6-K where it
is tagged) are used for [the last twelve months](#the-last-twelve-months). filings.xbrl.org can
list a report under the wrong year, so the year is read from the report itself.

**Tags.** XBRL gives each reported number a tag, such as `ifrs-full:Revenue`. Several tags can
mean the same item, so each item has a list of tags in order of preference (`ITEMS` in
[tags.py](../src/ifrsflow/tags.py)), and the first one the report uses is taken. Segment and
other breakdowns are ignored.

**Periods.** Income and cash flow figures must cover 350–380 days, which lets in 52- and 53-week
years and leaves out quarters. Balance sheet figures must be from a fiscal year end. A fiscal
year is named after the calendar year it ends in; one ending on January 1–7 belongs to the year
before.

**Restatements.** Every report is stored as its own version. The workbook uses the most recent
annual report that shows a year, so restated figures replace the original ones. A company
usually corrects only one or two earlier years. Johnson & Johnson, for example, lowered its 2021
revenue by 16% after separating its consumer business, but not its 2020 revenue, so growth from
2020 to 2021 means little. Changes of more than 2% are noted on the Ratios and Sources sheets.
Per-share figures, share counts and debt are exceptions, explained below.

**Filled-in values** always follow from other reported figures and are noted on the Sources
sheet:

- *Gross profit* = revenue − cost of revenue, for companies using US GAAP. IFRS companies with a
  comparable figure report it themselves. Oil and gas companies are left blank: the only cost
  ConocoPhillips tags is that of the oil and gas it buys to sell, without its own production.
- *Total liabilities* = total liabilities and equity − equity, and minus what US companies
  report between the two (temporary equity).
- *Equity of owners of the parent* = total equity − non-controlling interests, or the other way
  round, if only one is tagged.
- *Share count* = net income / diluted EPS, if no count is tagged. This is the year's average,
  so market cap is somewhat off if shares were bought back or issued during the year (Ahold
  Delhaize 2025: about 2%). EPS is rounded to the cent, which adds an error of several per cent
  when EPS is small. If the average changed by over 20% from the year before, market cap is
  blank for that year (Figma 2025: 337 million on average, 513 million at the end).
- *Interest expense* = all finance costs, if interest is not tagged separately. They can include
  exchange losses. Companies also differ in whether interest on leases is included, so compare
  interest coverage between companies with care. The Summary's label says "all finance costs"
  when that is the case (Nokian Tyres).

**EBITDA** = operating income + depreciation and amortisation. If a company tags depreciation
only (Alphabet), EBITDA is blank rather than too low. If depreciation and the amortisation of
intangible assets are separate lines, in the quarterly reports too, they are added up (Intel, GE
Vernova, Gilead). IFRS companies with two lines and no total are added up too (UMC). A tagged
total that is smaller than these two together is not used: the notes can have a total of only a
part (NetApp). A total that has the use of rented buildings in it is not used either (Grainger).
The figure is blank if a European company tags a larger amount under a name of its own (CD
Projekt). Some companies, such
as Equinor, Neste and Novo Nordisk in some years, tag only a figure that includes write-downs.
The Sources sheet says so when that is the case.

**Capital expenditure** is purchases of property, plant and equipment. Kesko, Nokia, Nokian
Tyres and Kempower report them on one line with intangible assets, so their figure includes
both, and their free cash flow is lower than it would be without intangibles. Others, such as
Atlas Copco, Carlsberg and TSMC, report the intangible assets apart, and they are then left out.
The same goes for development costs (H&M), but exploration assets that an oil company buys are
added (Ecopetrol). The Sources sheet says which years, and the amount.

**Operating income** is left blank when it is over 10% more than profit before
tax, interest and other income add up to in most years. Losses from repaying debt early and the
like are taken into account. Honeywell tags the profit of its segments that way:
8,127 for 2025, when its operating income was 6,044. For an IFRS company it must be so in every
year, as Agnico Eagle until 2022: exchange losses can explain some years (Petrobras).

**EPS and dividends in the wrong unit.** Each report's EPS is compared with its net income /
average shares, and its dividend per share with dividends paid / average shares. If the tagged
figure is about 100, 1,000 or 1,000,000 times too large, it is divided by that, with a note: GSK
tags pence as pounds, and Bloom Energy once tagged −590.00 for −0.59. A dividend is divided by 100
only if the result fits what was paid, or if it looks like pence in at least two years: a large
special dividend is kept. An EPS that is far off in another way, or positive when there was a loss,
is not used. A loss per share with a small profit is kept if the tagged preferred dividends explain
it.

**EPS** that still does not fit net income / average shares is replaced by that of the next
report, if that one does, with a note (SQM 2021). If only a later report shows a year's EPS, it is
used, but not if it looks to be on the basis of a later share split. EPS from continuing
operations is used when a company tags nothing else and has sold no business.

**Dividend per share** is blank for a US company if dividends paid / average shares is over 15%
more, also together with the year before. ConocoPhillips tagged only its ordinary dividend for
2022–2024: 2.11 for 2023, when it paid 4.61. With preferred stock the limit is 100%, as the
amount paid can include preferred dividends. One quarter's dividend tagged for the year is
replaced if another report has the whole (AIG). For an IFRS company it is not used if it is over 15%
less than what was paid per share both in the year and in the next one, and the year before or
after looks the same, or if it is over 25% less: it is then the final dividend without the interim
one (Greggs: 0.50 of 0.69). The dividend tagged as paid in the year replaces it, if it fits the
amount paid (ING: 1.086 for 2025, not 0.736). Otherwise the cell is blank. If a company tags only
what it paid in the year, and not the dividend for the year, that is used, with a note (BAT). The
payout ratio uses the dividends paid.

**Banks, insurers and brokers** are recognised from their tags: deposits of customers, insurance
liabilities or, for a broker, money owed to customers of over 10% of the assets (Interactive
Brokers), and no current assets or liabilities in the newest report. Net debt, EV, free cash
flow and what is calculated from them are then blank. P/E, P/B, ROE and dividends work as for
others. The Summary says so at the top and leaves out the rows, checks and charts that do not
suit them, and the Graham value too. If a bank tags no total revenue, it is net interest income +
other income, with a note (M&T 2025: 9,690). American Express is counted the same way. This is
done only for companies with customer deposits, or if the sum is not smaller than the tagged
revenue. Their debt and cash rows show only the lines that the reports tag. Operating income that
is the same as revenue is left blank (ING). If a bank
or an insurer has no revenue for the last twelve months, the Summary shows that of the last
fiscal year, with the year in the label.

**Blank ratios.** A ratio is blank if an input is missing, or if it would divide by zero or by a
negative number: a P/E of a loss or a return on negative equity means nothing. The "Missing
inputs" row below the Valuation table says what is missing and which figures it leaves blank.
The row is there only when it is needed. The Summary says the same for its own rows, in short. A
dividend yield of "none reported" means that no report shows a dividend. Rows that are blank in
every column are named below the statements and the Ratios table.

**Charts.** Each chart on the Summary starts from the first year with all its figures. The
margins chart also leaves out the years up to the last one with a margin below −200%: a
start-up's early margins, such as Rivian's −8,000%, would flatten the others.

## The last twelve months

An annual report can be over a year old before the next one comes out. When a US company has
filed a quarterly report after its last annual one, the newest figures are used for the "Latest"
valuation, the DCF and the tables on the Summary:

> last twelve months (LTM) = last fiscal year − the same months of last year + this year so far

NVIDIA's EPS in December 2026: 4.90 (year to January 2026) − 3.14 (nine months to October
2025) + 7.55 (nine months to October 2026) = 9.31. The Last 12 months sheet shows these parts
for each figure.

- **Balance sheet and share count**: from the newest quarterly report. The number of shares for
  market cap is the one on its cover, usually a few weeks newer still. If the cover has only a
  count per share class (Alphabet), the balance sheet's count is used, when it is within 20% of
  the average behind EPS (that of the quarter, if given). If it is not, market cap uses the
  average, with a note on the Sources sheet.
- **EPS when the share count has changed a lot**: the three parts are then per different share
  counts and cannot be added up. If the error would be over 3%, EPS is net income / average
  shares of the twelve months, with a note. Figma, September 2026: −1.07, not −3.71 + 3.68 −
  0.64 = −0.67.
- **EPS with a wrong part**: if the sum does not fit net income / average shares because the tagged EPS
  of one part is far above its own net income / shares, EPS is blank, with a note.
- **Dividend per share** that is tagged only by quarter (Bristol Myers) is the sum of the
  quarters.
- **Same tag**: the three parts of a figure must have the same tag, or tags the company itself
  has used for the same amounts. Three tags for buying property, plant and equipment also count as
  the same, if no report has two of them (WEC). Otherwise the figure is blank and the Sources sheet says so.
- **Restated figures**: after a spin-off, a company restates last year's months at once but the
  full year only in the next annual report. An amended annual report can do the opposite. Such
  parts do not belong together, so the figure is blank if this would move it by more than 2%
  (Honeywell's revenue after its spin-off in 2026). The same goes for months that no earlier
  report had, if they do not fit the months around them (FedEx, 2026).
- **Growth** compares with the same months one and five years earlier, calculated in the same
  way.
- **Share splits** after the annual report are recognised from last year's months: a split
  changes their EPS and share count in the new report, while a merger or a buyback does not. If
  the reports do not settle it, EPS and dividend per share are blank.
- **Dividends paid** can include a payment too many or too few, because quarters do not end on
  the same date every year. Coca-Cola's twelve months to October 2026 have five payments. If the
  amount differs by over 10% from dividend per share × average shares, the payout ratio, the
  shareholder yield and dividends / free cash flow use the latter. The Cash flow sheet shows
  both.
- **Share buybacks** that cannot be calculated leave the shareholder yield blank. A company that
  tags none counts as having none.
- **Dividend yield, newest quarter × 4** is the yield at the current dividend. The ordinary
  dividend yield is behind when the dividend has just been raised. It is shown only if all of
  the last four quarters had a dividend, so not for a company that pays once or twice a year. A
  dividend over 25% larger than the one before may be a special one, so it counts from its
  second payment on (NVIDIA, 2026: 0.01, 0.25 and 0.25). If the reports do not show every
  quarter, the totals of last year and this year must be about 4 and 1–3 times the newest
  dividend.

If there is no newer quarterly report, the last fiscal year is used. Companies from
filings.xbrl.org always use it, because it has no interim reports. So do foreign companies at
the SEC whose interim reports have no tagged figures.

**A newer report without figures.** SEC's list of filings can have a report whose figures are not
in its data yet (Duke Energy's two last quarterly reports in December 2026). The list is
downloaded with the figures, and the Summary then gives the date of that report.

**Warnings about old data** on the Summary, counted to the day the workbook is made:

| Shown when | |
|---|---|
| Share price | over 7 days old, without a date, or dated in the future |
| Figures | over 200 days old |
| Reports | last looked for over 7 days ago, never read, or a newer one could not be used |
| Bond yield | over 30 days old, dated in the future, or without a date in the `source` text |

**Profit from outside operations.** EPS includes investment gains, which may not come again, and
the share of associates' profit, which usually does (Coca-Cola). When these and other items
outside operations are over 10% of profit before tax, the Summary says so and gives the P/E
without them: P/E × profit before tax / operating income. This assumes the same tax rate. The
Graham value and PEG are affected too.

**Discontinued operations.** Net income, EPS and P/E include the profit from a business that has
been sold. The Summary says so when it is a large part of net income.

**Dividends that were cut.** The Summary says so if the newest quarter × 4 is under 75% of the
dividend of the last twelve months (Honeywell after its spin-off).

**Peak earnings.** If EPS is over twice its average of the last five fiscal years (at least
three, adjusted for splits), the Summary says so. P/E, Graham and DCF assume that profits stay
at the new level. That can be true for a growing company and false for one at the top of its
cycle. The same line warns if the growth starts from a weak year, with an EPS under 60% of that of
the two years before it (Booking in the pandemic: 0.37).

**Fair values far apart.** If the highest estimate is over 1.5 times the lowest, the Summary
gives the range and says to trust none of them much.

**A wrong price.** If P/E is below 0.3, or above 1,000 with a P/B above 50, the Summary and the
`excel` command ask to check the price: the decimal point may be in the wrong place.

## Debt and net debt

Companies tag debt in very different ways. The rules are in [debt.py](../src/ifrsflow/debt.py):

- **Interest-bearing debt** = borrowings + lease liabilities, all from one report. Its parts are
  listed under it on the Balance sheet. For US companies finance leases are included and
  operating leases are not. Some count finance leases in the debt they tag, so they are added only
  when the balance sheet lines or the principal of the debt show that they are not in it (Walmart:
  6,832). If that is not clear, the Sources sheet notes the amount. It also notes other debt that
  may or may not be included already.
- Coca-Cola's quarterly reports give its short-term debt as "loans and notes payable", a tag
  that can also mean other debt. It is counted because the annual reports show the same amounts
  as short-term borrowings, or as commercial paper and other borrowings. Without such proof it
  is only noted.
- If a company tags no borrowings, its financial liabilities are used instead. KONE reports its
  loans that way. They may already include the leases. The balance sheet shows it: if the other
  lines leave no room for the leases in the liabilities, they are not added (Nokian Tyres; Novo
  Nordisk's borrowings too). If the figures do not settle it, debt is blank. Such liabilities can
  include derivatives and unpaid purchase prices, so there is a note.
- **Leases of IFRS companies at the SEC** can be inside the borrowings (Vodafone, BAT,
  TotalEnergies) or a line of their own (Sanofi). The other lines of the balance sheet, the total
  of all financing, or how the company tags its leases can show which. If nothing does, they are
  added with a note, and the Summary warns when they are over 5% of the debt.
- The tag for borrowings is not always all of the debt. It is not used when it equals the bonds
  (Unilever) or the net debt (GSK), or is less than its parts. Novartis has only its long-term debt
  under it, so short-term debt is added.
- Commercial paper that is already in the current portion of the debt is not added again
  (Grainger). Convertible notes are the debt when a company has no other (DoorDash).
- SEC filings can tag a total twice, exactly in the balance sheet and rounded in the notes
  ("$2.6 billion"). The exact figure is used.
- **The total is left blank** when part of it seems to be missing: when debt worth more than 5%
  of the total has a tag the program does not know, when only bonds are tagged, when leases
  appear to be hidden in other liabilities, or when long-term debt is tagged at other dates but
  not for this year (GE Vernova). It is also blank when the tagged amounts contradict each
  other, such as current debt above all current liabilities, or debt above all liabilities.

**Net debt** = interest-bearing debt − cash − current securities, deposits and other short-term
investments. EV, the DCF value, net gearing and net debt / EBITDA use it. **Adjusted net debt**
also adds a net pension deficit, as KONE does. Pensions are read from IFRS tags only, so
companies using US GAAP do not have the row.

**Current securities** have their own rows under cash on the Balance sheet. Long-term ones do
not count: Apple's own net cash includes about 80 billion of them.

- Three tags, `MarketableSecurities`, `EquitySecuritiesFvNi` and
  `FinancialAssetsAvailableforsale`, do not say whether the securities are current. They are
  used only when they are exactly what the other lines leave of the current assets (Coca-Cola,
  NVIDIA, Novo Nordisk 2021).
- NVIDIA's annual report for 2026 does not tag them, but its next quarterly reports show the
  same date: that figure is used.
- Deposits that only a line of the notes shows are used when the other lines leave room for them in
  the current assets (CD Projekt).
- Cash that is tagged only together with short-term investments is not counted twice (Target), and
  restricted cash is left out if cash without it is tagged (AIG), also in another report for the
  same day. If it is not, the tagged restricted cash is subtracted, but only if that gave the right
  cash in most reports that tag both (Chevron). Money of customers is not the company's cash:
  Intercontinental Exchange tagged 148 billion with it for 2021.
- If none are tagged, they count as zero. But if the company has some at other dates, and over
  10% of its current assets has no line the program knows, net debt is blank (ConocoPhillips
  2021).
- Loan receivables can be included, if the company reports them on one line with deposits
  (KONE).

**Preferred stock** is part of a US company's equity but does not belong to the common shares.
It is subtracted from equity in P/B and from the DCF value, and added to EV, at book value.
Alphabet has had some since 2026. If preferred dividends are paid but no stock is tagged, the
Summary warns (PNC).

**Redeemable stock** is between liabilities and equity on a US balance sheet: preferred stock or
non-controlling interests that the owner can sell back (Lucid: 3,156). It is added to EV and
subtracted in the DCF.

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

EPS, dividend per share and the share count are taken as first reported, in each year's own
report. That way they match the share price of that time. In the last twelve months' columns
they are on the newest report's share basis.

**Shares outstanding** are without the company's own shares. The cover page of a foreign
company's report can include them. The count tagged as outstanding is then used (Nokia), or, if
there is only the number of issued shares, the year's average (SAP). The average is also used when
the cover page has the same 3% or more too many in eight reports in a row. Eli Lilly's has 943
million, with about 50 million that EPS leaves out, usually because a trust holds them for the
employees. A note says when the average is used.

If the next report shows the same year's EPS divided by 2, 3, 4, 10 or another usual split
ratio, a share split is assumed (for companies without a tagged EPS, from the average share count:
Trip.com), and EPS growth is calculated on the same basis for all years.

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

If the shares were split between the last annual report and the newest quarterly one, the latest
price is used only if `retrieved` is the filing date of the quarterly report or later. An older
or undated price may be from before the split, so the valuation is left blank with the reason.
It is also blank if you type in a split and the reports do not show whether they already count
it.

A file saved by Excel with Finnish settings (semicolons, decimal commas, dates such as
31.12.2025) works too.

### From EODHD

Get a free key at [eodhd.com](https://eodhd.com), add it to `.env` as `EODHD_API_KEY`, and run
`ifrsflow fetch COMPANY`. It fills the prices file; so does the first `ifrsflow excel COMPANY`
of the day, and later ones if the file is gone or lacks some of the years. It always asks for at
least ten years. Each time takes two calls, and one more the first time if the company is looked
up by ISIN. The free plan has 20 calls a day and about one year of prices, so older years
usually have to be typed in.

- A price whose source is not EODHD counts as yours and is never changed. If you correct a price
  that came from EODHD, change its source too.
- US companies are looked up by ticker. Companies in Finland, Sweden, Denmark and Norway are
  looked up by name on their home exchange with OpenFIGI. For others, or when there are several
  share classes, give the listing: `--symbol VOLV-B.ST`, and `--currency` if the program asks
  for it.
- The US ticker of a foreign company is refused, because it is usually an ADR, which can stand
  for more or less than one share.
- A year is left blank if the shares were split between the year end and the report.

## Fair value estimates

`assumptions.csv` holds four percentages, used for every company. A blue cell on the DCF sheet
can be changed to try something out, but only the file is kept.

| Assumption | Starting value | |
|---|---:|---|
| `bond_yield` | 6.15 | Moody's Aaa corporate bond yield on 2026-12-29, [FRED series DAAA](https://fred.stlouisfed.org/series/DAAA). Change the value and the date in the file yourself |
| `growth_cap` | 15 | Highest yearly growth used |
| `discount_rate` | 9 | The yearly return wanted; a choice, not a measured figure |
| `long_term_growth` | 2.5 | Growth after year 10; also a choice |

**Growth** is the yearly average growth of EPS over five years, at most the cap. Without a cap,
NVIDIA's growth of about 100% a year would give a Graham value of several times the share price.

**Graham value** = diluted EPS × (8.5 + 2 × growth) × 4.4 / bond yield, with growth and yield in
per cent.

**PEG** = P/E / growth. It uses the growth without the cap, as on the Valuation sheet. It is blank if
the growth is below 2% a year: divided by almost nothing, it says nothing about the price.

**DCF value.** The free cash flow of the last twelve months, or of the last fiscal year if there
is no newer report, grows at the growth rate above for five years, and the growth then slows
evenly to the long-term rate in year 10. The value of the years after that is FCF of year 10 ×
(1 + long-term growth) / (discount rate − long-term growth). Everything is discounted to today,
net debt, non-controlling interests, preferred and redeemable stock (at book value) are
subtracted, and the rest is divided by the shares used for market cap.

Simplifications:

- Free cash flow is operating cash flow − capital expenditure, usually after interest paid.
  Subtracting net debt as well counts the cost of debt partly twice, so the value is too low for
  companies with a lot of debt.
- Long-term securities are not counted as cash, which lowers the value of companies that have
  many.
- One unusual year of free cash flow moves the whole result. "DCF value, 3-year average cash
  flow" starts from the average of the last three fiscal years instead: if the two are far
  apart, trust neither much.
- Pay in shares is not a cash cost, so it is not deducted. The value is too high for companies
  that use it a lot.
- The value is blank if free cash flow is zero or negative, or if net debt is larger than the
  value of the business. It does not suit banks and insurers, so their workbooks have no DCF
  sheet.

## Trends and red flags

A trend follows the change over five years, or over one year if there is no figure that old. It
counts as stable within ±5% for revenue, EPS and free cash flow, ±1 percentage point for the
operating margin, ±2% for the share count, and ±5% of total assets for net debt. Less debt and fewer
shares count as improving. EPS and share counts are adjusted for splits.

The trend is "Mixed" if the last year points the other way: it got worse although the five years
did not, or it got better although they got worse. The same limits apply to one year.

Changes that say little as a percentage are shown in words: over 1,000% (or 100 percentage
points), and those from or to a loss, such as "turned to profit". From a loss to a loss is "Not
comparable".

If a company has later restated the revenue of a year after the start of the five years by more
than 2%, but not the start itself, a warning says that the five-year changes are not comparable.
Johnson & Johnson's figures of 2020–2021 still include the consumer business it separated in
2023.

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

The limits are common rules of thumb and do not fit every industry: many healthy retailers have
a current ratio below 1. "No data" means that a figure is missing, so the check could not be
done. Checks that do not apply are left out: dividends if none are paid, and profit from outside
operations if there is no profit before tax.

## Checks

`ifrsflow fetch` prints how many checks passed. A failed check is a warning about the report's
data; the figures are stored anyway. Only annual reports are checked.

- Assets equal liabilities plus equity.
- Gross profit equals revenue minus cost of revenue.
- Total assets are not 100 times larger or smaller than in the company's other years, which
  would mean a wrong unit.
- A dividend per share above 100 is not also over 100 times EPS, which would mean a wrong unit.
  Such a value is left out of the workbook.
- Capital expenditure is not a negative number.
- Revenue and total assets are present.

The workbook has its own checks of the figures it shows. These leave a figure blank, with a note:

- Revenue, total assets, equity and share counts are not about 1,000 or 1,000,000 times those of
  the years next to them.
- Operating income fits profit before tax, and EPS and the dividend fit net income and dividends
  paid (see above).
- Debt is not more than all liabilities.

These give a warning on the Summary:

- Assets equal liabilities + equity (within 1%).
- Interest is not over 12% of the debt, and the tagged principal is not over 1.15 times the debt:
  part of the debt could be missing. Only for US companies, and not for banks.
- The net debt that an IFRS company itself tags is within 15% of the debt from the one here, with or
  without leases. Companies count it in different ways, so this can also be a difference of
  definition (SQM).
- No short-term loans have been drawn, over 5% of the debt, without any short-term debt being
  tagged (Robinhood).
- EPS × average shares is within 10% of net income. If it is not, preferred stock or other owners
  usually have a part of the profit (Lucid).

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

Untouched downloads are kept in `data/raw/`, except that a company that is new after a
reorganisation has the figures of the old company added to its file. After a program update,
`ifrsflow fetch --offline COMPANY` rebuilds a stored company from them.

## Known limits

- Some reports have no publication date on filings.xbrl.org. The date they were added there is
  used, which can be much later, so `--as-of` may miss them.
- Dividend per share is often not tagged by IFRS companies (KONE, or Novo Nordisk in its
  European reports; its reports to the SEC have it), which leaves the dividend yield blank.
- A company with several share classes, such as Berkshire Hathaway, may tag EPS and share counts
  only by class. The SEC's data leaves such figures out, so P/E, P/B and market cap are blank.
- If share classes have different prices (Atlas Copco, Carlsberg), market cap counts all shares at
  the price of the one given. It was 3.9% too high for Atlas Copco and 2.5% too low for Carlsberg.
  The reports have no prices, so the workbook cannot tell.
- Revenue is what the company tags as revenue. Equinor puts the tag on "total revenues and other
  income", which is 1% more than its revenues.
- Only headline cash flow items are included: operating cash flow, capital expenditure,
  dividends and share buybacks.
- If a company stops tagging an item, it is blank from then on. Apple has not tagged interest
  expense since 2023, so its later ROI and interest coverage are blank.
- If the reporting currency has changed, only the years in the latest currency are shown.
- After a company reorganisation SEC's ticker can point to a new company with no annual reports
  yet, as with ExxonMobil in 2026. The earlier figures are then read from the old company's
  reports, with a note, if SEC's filings show which company it was. If they do not, there are
  none.
- GLEIF does not know every ISIN. Use the name or LEI if one is not found.
- Transition reports (10-KT), which cover less than a year, are not used.
