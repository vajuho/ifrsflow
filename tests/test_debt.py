"""debt.evaluate against published figures.

Amounts are in millions, as tagged in each company's annual report; the expected totals
are the interest-bearing debt the companies publish themselves.
"""

import pytest

from ifrsflow.debt import (
    COMPLETE,
    INCOMPLETE,
    LEASES_ONLY,
    SHORT_TERM_ONLY,
    Debt,
    choose,
    drop_partial_years,
    evaluate,
)


def debt(us=False, current_liabilities=None, **items):
    tag = "us-gaap:X" if us else "ifrs-full:X"
    tagged = {k: v if isinstance(v, tuple) else (v, tag) for k, v in items.items()}
    return evaluate(tagged, notes_tagged=us, current_liabilities=current_liabilities)


def total(d):
    assert d.status == COMPLETE, d.problem
    return sum(d.components.values())


@pytest.mark.parametrize(
    ("published", "items"),
    [
        # H&M 2025: 77,936 includes pension provisions of 389
        (
            77_936 - 389,
            {
                "loans_noncurrent": 18_330,
                "loans_current": 2_345,
                "lease_noncurrent": 44_903,
                "lease_current": 11_969,
            },
        ),
        # Kesko 2025; its other financial liabilities are not debt
        (
            3_572.6,
            {
                "other_borrowings_noncurrent": 1_285.9,
                "other_borrowings_current": 189.3,
                "lease_noncurrent": 1_752.9,
                "lease_current": 344.6,
                "other_fin_liab_noncurrent": 61.3,
            },
        ),
        # OMV 2025
        (
            7_997,
            {
                "bonds_noncurrent": 5_703,
                "bonds_current": 1_050,
                "other_borrowings_noncurrent": 0,
                "other_borrowings_current": 101,
                "lease_noncurrent": 878,
                "lease_current": 265,
                "other_fin_liab_noncurrent": 210,
                "other_fin_liab_current": 827,
            },
        ),
        # Kemira 2025: financial liabilities at amortised cost
        (
            748.4,
            {
                "fin_liab_noncurrent": 642.5,
                "fin_liab_current": 105.9,
                "other_fin_liab_noncurrent": 13.3,
            },
        ),
        # KONE 2024: loans tagged as (other) financial liabilities
        (845.6, {"fin_liab_noncurrent": 700.5, "other_fin_liab_current": 145.1}),
    ],
)
def test_published_totals_european_companies(published, items):
    assert total(debt(**items)) == pytest.approx(published, rel=0.0005)


@pytest.mark.parametrize(
    ("published", "items"),
    [
        # J&J 2025: short-term borrowings already include the 2,000 current portion
        (
            47_933,
            {
                "debt_noncurrent": 39_438,
                "debt_current": 2_000,
                "short_term_borrowings": 8_495,
                "debt_current_total": 8_500,
                "debt_total": 41_438,
            },
        ),
        # Coca-Cola 2024: commercial paper and other short-term borrowings
        (
            44_522,
            {
                "debt_noncurrent": 42_375,
                "debt_current": 648,
                "commercial_paper": 1_139,
                "other_short_term_borrowings": 360,
            },
        ),
    ],
)
def test_published_totals_us_companies(published, items):
    assert total(debt(us=True, **items)) == pytest.approx(published, rel=0.0005)


@pytest.mark.parametrize(
    ("reason", "items"),
    [
        # Airbus 2025: 14,249 published, 5,809 in the tags that are recognised
        (
            "LongtermFinancingLiabilities",
            {
                "other_fin_liab_noncurrent": 4_809,
                "other_fin_liab_current": 1_000,
                "debt_other_tags": (9_063, "airbus:LongtermFinancingLiabilities"),
            },
        ),
        # Huhtamäki 2025: 1,583.9 published
        (
            "InterestBearing",
            {
                "short_term_borrowings": 95.5,
                "debt_other_tags": (1_319.9, "huh:NoncurrentInterestBearingLiabilities"),
            },
        ),
        # Volvo 2025: its other loans are not tagged at all
        ("only bonds", {"bonds_noncurrent": 82_620, "bonds_current": 64_960}),
        # Ahold Delhaize 2025: 18,404 published, leases inside other financial liabilities
        (
            "leases may be hidden",
            {
                "debt_noncurrent": 4_577,
                "other_fin_liab_noncurrent": 10_733,
                "other_fin_liab_current": 3_582,
            },
        ),
    ],
)
def test_incomplete_debt_is_not_summed(reason, items):
    d = debt(**items)
    assert d.status == INCOMPLETE and d.components == {}
    assert reason in d.problem


def test_small_unmapped_debt_is_only_noted():
    d = debt(
        debt_noncurrent=2_030.5,
        short_term_borrowings=62.4,
        lease_noncurrent=582.3,
        lease_current=33.0,
        debt_other_tags=(91.2, "vopak:BankOverdrafts"),
    )
    assert total(d) == pytest.approx(2_708.2)
    assert "vopak:BankOverdrafts" in d.notes[0]


def test_lines_by_kind_are_added_unless_they_break_down_the_total():
    # CIRSA 2025 shows bonds and other borrowings on separate lines
    lines = {
        "bonds_noncurrent": 1_805.7,
        "debt_noncurrent": 32.1,
        "bonds_current": 16.9,
        "short_term_borrowings": 64.4,
    }
    assert total(debt(**lines)) == pytest.approx(1_919.1)
    assert total(debt(debt_noncurrent=900, bonds_noncurrent=600, loans_noncurrent=300)) == 900
    # SEC filings tag the notes, where the kinds are always a breakdown
    ifrs_filer_at_sec = {
        k: (v, "ifrs-full:X") for k, v in {"debt_noncurrent": 900, "bonds_noncurrent": 600}.items()
    }
    assert total(evaluate(ifrs_filer_at_sec, notes_tagged=True)) == 900


def test_leases_are_not_added_to_total_financial_liabilities_of_sec_filers():
    items = {
        k: (v, "ifrs-full:X")
        for k, v in {
            "fin_liab_noncurrent": 500,
            "fin_liab_current": 300,
            "lease_noncurrent": 80,
            "lease_current": 20,
        }.items()
    }
    assert total(evaluate(items, notes_tagged=True)) == 800
    assert total(evaluate(items, notes_tagged=False)) == 900  # separate lines in ESEF


def test_total_long_term_debt_when_the_split_is_incomplete():
    d = debt(us=True, debt_current=60, debt_total=610, commercial_paper=25)
    assert total(d) == 635


def test_current_total_already_includes_short_term_borrowings():
    assert total(debt(debt_noncurrent=500, debt_current_total=100, short_term_borrowings=40)) == 600
    assert (
        debt(debt_noncurrent=500, debt_current_total=100, short_term_borrowings=140).status
        == INCOMPLETE
    )


def test_current_debt_cannot_exceed_current_liabilities():
    d = debt(debt_noncurrent=500, debt_current_total=900, current_liabilities=800)
    assert d.status == INCOMPLETE


def test_the_filing_with_complete_debt_is_chosen():
    # KONE 2022: its own report tags part of the loans with a KONE tag, the next one does not
    own = debt(
        other_fin_liab_noncurrent=417.9,
        other_fin_liab_current=9.9,
        debt_other_tags=(106.1, "KONE:CurrentPortionOfNonCurrentLoans"),
    )
    following = debt(other_fin_liab_noncurrent=417.9, other_fin_liab_current=116.0)
    assert choose([own, following]) is following
    assert choose([]) is None


def test_years_with_only_part_of_the_debt_are_dropped():
    years = {
        2022: Debt(COMPLETE, {"debt_noncurrent": 500}),
        2023: debt(us=True, commercial_paper=20),
        2024: debt(lease_noncurrent=5),
    }
    assert [years[2023].status, years[2024].status] == [SHORT_TERM_ONLY, LEASES_ONLY]
    checked = drop_partial_years(years)
    assert checked[2023].status == checked[2024].status == INCOMPLETE
    # a company that never tags long-term borrowings keeps what it has
    only_leases = {2023: years[2024]}
    assert drop_partial_years(only_leases) == only_leases


def test_nothing_tagged():
    assert debt(cash=5) is None


def test_unmapped_debt_of_us_companies():
    notes = (5_000, "us-gaap:SeniorLongTermNotes")
    assert debt(us=True, short_term_borrowings=100, debt_other_tags=notes).status == INCOMPLETE
    assert debt(us=True, debt_noncurrent=500, debt_other_tags=notes).status == INCOMPLETE
    # a part of the total, as usual in the notes to the accounts
    d = debt(us=True, debt_noncurrent=6_000, debt_current=100, debt_other_tags=notes)
    assert total(d) == 6_100 and d.notes == []


def test_us_finance_leases_are_noted():
    d = debt(us=True, debt_noncurrent=500e6, debt_current=1e6, finance_lease_noncurrent=40e6)
    assert total(d) == 501e6
    assert "Finance leases of 40.0 million are not added" in d.notes[0]


def test_a_rounded_total_from_the_notes_is_not_new_debt():
    """Johnson & Johnson tags short-term borrowings, which include the current part of the
    long-term debt, and the same amount as "$2.6 billion" in the notes."""
    d = debt(us=True, debt_noncurrent=32_635e6, debt_current=1_799e6,
             short_term_borrowings=2_631e6, debt_current_total=2_600e6)
    assert total(d) == 35_266e6  # 2020
    d = debt(us=True, debt_noncurrent=39_438e6, debt_current=2_000e6,
             short_term_borrowings=8_495e6, debt_current_total=8_500e6)
    assert total(d) == 47_933e6  # 2025, as published
    # the rounded total can also stand for the sum of the parts
    d = debt(us=True, debt_noncurrent=5_000e6, debt_current=1_010e6,
             short_term_borrowings=2_020e6, debt_current_total=3_000e6)
    assert total(d) == 8_030e6


def test_an_exact_total_is_used_as_it_is():
    d = debt(us=True, debt_noncurrent=5_000e6, debt_current=1_010e6,
             short_term_borrowings=2_020e6, debt_current_total=3_456e6)
    assert total(d) == 8_456e6
