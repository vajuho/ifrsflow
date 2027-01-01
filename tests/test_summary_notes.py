from __future__ import annotations

import pytest
import test_ltm
from test_ltm import payload
from test_sheets import starting

workbook = test_ltm.workbook
COUNTS = ("dei", "EntityCommonStockSharesOutstanding"), ("us-gaap", "CommonStockSharesOutstanding")
NOTE = "Market cap uses the average number of shares"


@pytest.mark.parametrize("counted", [True, False])
def test_the_summary_says_when_market_cap_uses_average_shares(workbook, counted):
    data = payload()
    if not counted:
        for taxonomy, tag in COUNTS:
            data["facts"].get(taxonomy, {}).pop(tag, None)
    note = starting(workbook(data)["Summary"], NOTE)
    assert (note is None) == counted


def test_without_a_price_there_is_no_note_about_market_cap(workbook):
    data = payload()
    for taxonomy, tag in COUNTS:
        data["facts"].get(taxonomy, {}).pop(tag, None)
    assert starting(workbook(data, price="latest,,USD,,,")["Summary"], NOTE) is None
