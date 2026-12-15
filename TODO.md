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

3. Done (2026-12-15) for FY2024 with KONE's published B-share close of EUR 47.00
   (Annual Review 2024): market cap 24,300 against KONE's 24,324 (-0.1%, the share
   count is net income / EPS rounded to 1.84), P/E 25.5 against 25.57 (KONE divides by
   unrounded EPS). Still to do: run `ifrsflow prices 2138001CNF45JP5XZK38` with your
   own EODHD key and check that EODHD's close for 2024-12-30 is 47.00.
4. Done: KONE's financial liabilities are its loans including leases (700.5 + 145.1
   plus the pension liability make KONE's 987.1 of interest-bearing liabilities).
   Nokia's other current financial liabilities (derivatives) are already ignored,
   because Nokia tags its current borrowings. Coca-Cola and J&J do not use the
   fallback. Neste tags its borrowings only with its own extension tags, so its
   interest-bearing debt and net debt are blank (open: map Neste's extension tags?).

## Main goal: working valuation ratios (P/E, market cap, EV, P/B, EV/EBITDA, yields)

5. Done: EOD Historical Data (EODHD), free plan (20 calls a day, about one year of
   history, personal use only, no redistribution). OpenFIGI (free, no key) finds the
   ticker of ESEF companies by name on the home exchange.
6. Done: `ifrsflow prices <company>` (README, "Prices from EODHD"). Needs
   `EODHD_API_KEY` in `.env`.
7. AAPL done end to end with EODHD's `demo` token (FY2017-FY2026 and the latest
   close, with the 2020 4:1 split). KONE: the ticker KNEBV.HE is found and stored, but
   the demo token does not cover it; run it again with your own key.
   The recorded EODHD responses in `tests/fixtures/eodhd/` are git-ignored (EODHD
   terms), so their tests skip on a fresh clone; re-record them with
   `EODHD_API_KEY=demo ifrsflow prices AAPL` and copy `data/raw/eodhd/AAPL.US_*.json`.

## Smaller open items

8. Done: net debt follows the company: interest-bearing debt + net pension deficit -
   cash - current deposits, loan receivables and investments (IFRS tags only). KONE
   2024: -827.0 against the reported -831.2; the 4.2 difference is KONE's non-current
   loans receivable (4.4), which its filing does not tag.
9. Done for companies priced with `ifrsflow prices` (KONE: KNEBV.HE).
11. Done: Stockholm, Copenhagen and Oslo in the ticker lookup (README, "Prices from
    EODHD"). Open: share classes in Oslo, and other countries, still need `--symbol`.
12. Done: the Valuation sheet's "Missing inputs" row (and the `excel` output) says why
    a valuation value is blank.
13. Open: Volvo tags its bonds issued with standard tags but its other loans (2023:
    company-specific tags, 2024-25: not at all), so its debt and net debt are blank.
    Novo Nordisk tags no equity attributable to owners (it has no minority interests),
    so its P/B is blank; it did not tag its 2024 marketable securities (10,653).
10. On Windows, `fetch --offline` still looks up LEIs online at GLEIF, and that lookup
    failed with a certificate error there.

Price files (`prices/`) are excluded from git, so prices entered on one machine stay
on that machine.
