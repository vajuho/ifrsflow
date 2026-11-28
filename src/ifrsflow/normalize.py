from __future__ import annotations

# Starter mapping from taxonomy tags to canonical item names. Extend and verify
# against real data: companies use different tags for the same concept.
TAG_MAP: dict[str, str] = {
    # us-gaap
    "Revenues": "revenue",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
    "SalesRevenueNet": "revenue",
    "NetIncomeLoss": "net_income",
    "Assets": "total_assets",
    "Liabilities": "total_liabilities",
    "StockholdersEquity": "total_equity",
    # ifrs-full
    "Revenue": "revenue",
    "ProfitLoss": "net_income",
    "Equity": "total_equity",
}


def normalize(raw_payload: dict) -> list[dict]:
    """Convert raw source data to rows: {fiscal_year, period_end, filed_date,
    statement, item, value, unit}.

    TODO (you): this is the core of the project. Questions to settle:
    - several tags map to one item: which has priority?
    - annual vs quarterly facts: how do you filter to full-year values?
    - restatements: same period reported twice, which do you keep?
    """
    raise NotImplementedError
