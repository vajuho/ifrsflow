# ifrsflow

Pipeline that ingests, normalizes and validates annual report financials
(US and European listed companies) into DuckDB for analysis.

```
resolve company -> route to source -> ingest (raw) -> normalize -> store -> validate -> analyze
```

## Status
v1 in progress: EDGAR adapter, 10 companies, income statement + balance sheet.

## Setup
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # fill in SEC_USER_AGENT
pytest
```

## Design notes
- Raw responses are stored untouched in `data/raw/` so normalization can be re-run without refetching.
- Each source implements the `Source` protocol (`sources/base.py`); adding a country = adding one module.
- Writes must be idempotent: running the same fetch twice must not duplicate rows.
- Every filing keeps `filed_date` to avoid look-ahead bias in later analysis.
