from __future__ import annotations


def check_balance_sheet(assets: float, liabilities: float, equity: float,
                        rel_tol: float = 0.005) -> bool:
    """Accounting identity A = L + E, within a relative tolerance."""
    if assets == 0:
        return liabilities + equity == 0
    return abs(assets - (liabilities + equity)) / abs(assets) <= rel_tol
