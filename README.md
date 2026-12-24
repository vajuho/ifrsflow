# ifrsflow

Give it the name of a listed company, and it builds an Excel workbook from the company's
annual reports: income statement, balance sheet, cash flow, ratios and valuation, for up
to 10 years.

```bash
ifrsflow excel NVDA
```

<img src="docs/summary.png" alt="Summary sheet of the NVIDIA workbook in Excel: key figures, valuation and charts" width="520">

- **Real figures, with their source.** The numbers come from the machine-readable (XBRL)
  reports that companies file with the authorities. The workbook's Sources sheet names the
  report and tag behind each reported figure.
- **Live formulas.** Every ratio is an Excel formula, so you can click it and see how it is
  calculated.
- **Blank instead of wrong.** When a figure is missing or incomplete, the cell stays empty.
  For debt and valuation the workbook also says why.
- **English and Finnish.** Rows and ratio definitions are in both languages.

It covers US companies (from [SEC EDGAR](https://www.sec.gov/edgar)) and many European ones
(from [filings.xbrl.org](https://filings.xbrl.org), financial years 2020 onwards).

### How close is it?

A check with another company: KONE, financial year 2025, EUR million, against KONE's own
year-end report.

| | Workbook | Published |
|---|---:|---:|
| Return on equity | 34.6% | 34.7% |
| Market cap, at KONE's year-end price of EUR 60.56 | 31,405 | 31,362 |
| Net debt, adjusted the way KONE does it | −694.4 | −699.8 |
| Net gearing on that basis | −24.6% | −24.8% |

KONE's return on equity includes minority owners' share of the profit; the workbook's is for
KONE's own shareholders. The other differences come from rounded EPS and from items KONE does
not tag.

## Install

You need Python 3.10 or newer and git.

```bash
git clone https://github.com/vajuho/ifrsflow.git
cd ifrsflow
python3 -m venv .venv             # Windows: py -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -e .
```

**For US companies** you also need a contact address, because SEC asks automated programs
for one. Copy `.env.example` to `.env` and write your name and email in it. They are sent to
SEC only. European companies work without this.

## Use

Run the commands in the project folder: downloads, prices and workbooks are saved there.

The example is KONE, because European companies need no contact address.

**1. Get the data.**

```bash
ifrsflow fetch KONE
```

This downloads the reports, which can take a few minutes the first time, and makes a file for
the share prices, `prices/KONE_OYJ.csv`. With a free [EODHD](https://eodhd.com) key in `.env`
it also fills in the prices it can get
([how](docs/methodology.md#from-eodhd)).

**2. Type in the prices that are missing**, if you want P/E, market cap and the other
valuation figures. Share prices are not in annual reports.

| fiscal_year | fiscal_year_end | price | currency | source | retrieved |
|---|---|---|---|---|---|
| 2025 | 2025-12-31 | 60.56 | EUR | KONE year-end report | 2025-12-30 |
| latest | | *today's price* | EUR | *where you got it* | *its date* |

The file has two more columns, `fx_rate` and `split_since_report`, which can usually stay
empty ([when to use them](docs/methodology.md#share-prices)).

**3. Make the workbook.** It is saved as `exports/KONE_OYJ.xlsx`.

```bash
ifrsflow excel KONE
```

Run this again whenever you change the prices file.

**Which name to use.** A company name, US ticker, LEI or ISIN:

```bash
ifrsflow fetch AAPL                    # US ticker
ifrsflow fetch "Novo Nordisk"          # name; if several match, you get a list
ifrsflow fetch 549300A0JPRWG1KI7U06    # LEI, the company's international ID (Nokia)
ifrsflow fetch DK0062498333            # ISIN (Novo Nordisk); not all are known
```

**All commands**

| Command | What it does |
|---|---|
| `ifrsflow fetch COMPANY ...` | Downloads the figures and makes or updates the prices file. Prices you typed are not changed, if their source is not EODHD. `--file companies.txt` reads a list, `--no-prices` leaves the prices file alone |
| `ifrsflow excel COMPANY` | Writes the workbook. A new company is fetched first. `--refresh` fetches again, `--years 5` limits the years |
| `ifrsflow show COMPANY` | Prints the stored figures. `--as-of 2024-01-01` shows what was known on that day |
| `ifrsflow update-tickers` | Downloads SEC's list of tickers again |
| `ifrsflow help` | Shows this list; so does `ifrsflow` alone |

Add `--help` to any command for its options.

## What is in the workbook

| Sheet | Contents |
|---|---|
| Summary | Key figures, latest valuation and charts |
| Income statement, Balance sheet, Cash flow | Figures in millions, one column per year |
| Ratios | Profitability, liquidity, leverage and growth |
| Valuation | P/E, P/B, EV/EBITDA, yields and more, per year and at the latest price |
| Ratio definitions | The formula and meaning of each ratio |
| Market data | Share prices and exchange rates. Typing one here works at once, but is lost when the workbook is made again |
| Sources | Report, tag and filing date of each figure, and notes |

## Good to know

- **Some companies have gaps.** Companies choose their own tags. Volvo, Neste and Ahold
  Delhaize, for example, tag their debt so that the total cannot be read reliably, so their
  debt, net debt and EV are blank.
- **Companies change old figures.** When a later report corrects a year, the workbook uses the
  corrected figure. The Ratios sheet says which years are then not comparable.
- **Net debt is debt minus cash for every company**, so that companies can be compared. Many
  publish a figure of their own; a separate row adjusts for pensions and deposits.
- **Dividend yield is often blank** for European companies, KONE included, because many do
  not tag their dividend per share.
- **Banks and insurers** work only partly: they have no current assets, EBITDA and so on.
- **Not every European company is available.** filings.xbrl.org lacks some countries and
  companies, such as SAP and Siemens. Some of those file with SEC, so try the US ticker.

How figures are chosen, all definitions and the full list of limits:
**[docs/methodology.md](docs/methodology.md)**.

## For developers

```bash
pip install -e ".[dev]"
pytest
ruff check .
```

```
company name -> download reports -> choose figures by tag -> DuckDB database -> checks -> Excel
 resolver.py       sources/            normalize.py             storage.py    validate.py  excel.py
```

The tests need no network. The database, `data/processed/ifrsflow.duckdb`, can be queried
with SQL; its tables are described in the [methodology](docs/methodology.md#the-database).

Ideas for later: company-specific debt tags (Neste, Volvo), dividends per share for
companies that do not tag them, and more home exchanges for price lookup.

## Terms

This is a learning project, not investment advice. Check a figure against the company's
report before relying on it.

You may download, run and change the program for your own personal use and learning. It has no
open-source licence, so please ask before publishing or selling it or anything built on it.
The reports and prices belong to their sources and follow their terms. EODHD's prices are for
personal use and may not be passed on, so do not publish a workbook that contains them.
