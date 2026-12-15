# To do

## Setting up on the Mac

1. Clone or pull the repo, then:
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -e ".[dev]"
   cp .env.example .env   # set SEC_USER_AGENT
   pytest
   ```
   If you installed Python from python.org and get a certificate error, run
   "Install Certificates.command" from the Python folder in Applications.
2. Fetch the data again. The database, raw filings and price files are excluded
   from git, so the Mac starts empty: run `ifrsflow fetch 2138001CNF45JP5XZK38`
   (KONE) and any other companies you want.

## Checking the KONE fixes

3. Run `ifrsflow excel 2138001CNF45JP5XZK38`, fill in the closing prices in
   `prices/KONE_OYJ.csv`, and run it again. Compare the P/E and market cap with a
   published figure.
4. Export a few other companies and look at the interest-bearing debt rows on the
   Balance sheet. The new financial-liabilities fallback could pick up items such as
   derivative liabilities for some companies.

## Main goal: working valuation ratios (P/E, market cap, EV, P/B, EV/EBITDA, yields)

5. Find a share-price source that allows automated access and covers both Helsinki
   and US stocks. It needs to provide:
   - the latest price
   - the closing price on each fiscal year end
   - split information, because the workbook needs prices that are not split-adjusted
   - a way to find the ticker from an ISIN or LEI, since companies fetched from
     European (ESEF) filings have no ticker stored

   Candidates to check (none verified yet): EOD Historical Data, Financial Modeling
   Prep, Twelve Data, Alpha Vantage. For each, check the terms (are automated
   downloads allowed?), the cost, and whether the Helsinki exchange is covered.
   Yahoo Finance is out: it blocks automated clients.
6. Build it as an `ifrsflow prices <company>` command that fills the prices file.
   The workbook formulas and Market data sheet don't need to change, and prices
   entered by hand still take priority. Keep the API key in `.env`.
7. Test it on KONE (two share classes: use the B share price with the total share
   count) and on one US company with a past split, such as AAPL.

## Smaller open items

8. Net debt: decide whether short-term deposits should also be subtracted, the way
   KONE's own reported figures do. Right now only cash is subtracted.
9. The Ticker field on the Summary is blank for ESEF companies. Step 5 would fix this
   too.
10. On Windows, `fetch --offline` still looks up LEIs online at GLEIF, and that lookup
    failed with a certificate error there.

Price files (`prices/`) are excluded from git, so prices entered on one machine stay
on that machine.
