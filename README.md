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

NVIDIA, financial year 2026, USD million, against
[NVIDIA's own results](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2026):

| | Workbook | Published |
|---|---:|---:|
| Revenue | 215,938 | 215,938 |
| Gross margin | 71.1% | 71.1% |
| Net income | 120,067 | 120,067 |
| Short-term and long-term debt | 8,468 | 8,468 |
| Free cash flow | 96,676 | 96,575 |

The free cash flow differs because NVIDIA also subtracts 101 million of "principal payments on
property and equipment and intangible assets". The workbook uses one definition for every
company: operating cash flow minus capital expenditure.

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

The example is NVIDIA. It is a US company, so add your contact address to `.env` first, as
described above.

**1. Get the data.**

```bash
ifrsflow fetch NVDA
```

This downloads the figures and makes a file for the share prices, `prices/NVDA.csv`. European
companies can take a few minutes the first time. With a free [EODHD](https://eodhd.com) key in
`.env` it also fills in the prices it can get ([how](docs/methodology.md#from-eodhd)).

**2. Type in the prices that are missing**, if you want P/E, market cap and the other
valuation figures. Share prices are not in annual reports.

| fiscal_year | fiscal_year_end | price | currency | source | retrieved |
|---|---|---|---|---|---|
| 2026 | 2026-01-25 | *closing price* | USD | *where you got it* | *its date* |
| latest | | *today's price* | USD | *where you got it* | *its date* |

The file has two more columns, `fx_rate` and `split_since_report`, which can usually stay
empty ([when to use them](docs/methodology.md#share-prices)).

**3. Make the workbook.** It is saved as `exports/NVDA.xlsx`.

```bash
ifrsflow excel NVDA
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
  publish a figure of their own. Cash does not include marketable securities, which NVIDIA
  has a lot of. For European companies a separate row adjusts for pensions and deposits.
- **Dividend yield is often blank** for European companies, because many do not tag their
  dividend per share.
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
