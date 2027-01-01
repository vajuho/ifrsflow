from __future__ import annotations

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


def with_tags(items, tag):
    return {k: v if isinstance(v, tuple) else (v, tag) for k, v in items.items()}


def debt(us=False, current_liabilities=None, **items):
    tagged = with_tags(items, "us-gaap:X" if us else "ifrs-full:X")
    return evaluate(tagged, notes_tagged=us, current_liabilities=current_liabilities)


def ifrs_at_sec(**items):
    return evaluate(with_tags(items, "ifrs-full:X"), notes_tagged=True)


def total(d):
    assert d.status == COMPLETE, d.problem
    return sum(d.components.values())


@pytest.mark.parametrize("published,items", [
    # H&M 2025: 77,936 includes pension provisions of 389
    (77_936 - 389, {"loans_noncurrent": 18_330, "loans_current": 2_345,
                    "lease_noncurrent": 44_903, "lease_current": 11_969}),
    # Kesko 2025; its other financial liabilities are not debt
    (3_572.6, {"other_borrowings_noncurrent": 1_285.9, "other_borrowings_current": 189.3,
               "lease_noncurrent": 1_752.9, "lease_current": 344.6,
               "other_fin_liab_noncurrent": 61.3}),
    # OMV 2025
    (7_997, {"bonds_noncurrent": 5_703, "bonds_current": 1_050,
             "other_borrowings_noncurrent": 0, "other_borrowings_current": 101,
             "lease_noncurrent": 878, "lease_current": 265,
             "other_fin_liab_noncurrent": 210, "other_fin_liab_current": 827}),
    # Kemira 2025: financial liabilities at amortised cost
    (748.4, {"fin_liab_noncurrent": 642.5, "fin_liab_current": 105.9,
             "other_fin_liab_noncurrent": 13.3}),
    # KONE 2024: loans tagged as (other) financial liabilities
    (845.6, {"fin_liab_noncurrent": 700.5, "other_fin_liab_current": 145.1}),
])
def test_published_totals_european_companies(published, items):
    assert total(debt(**items)) == pytest.approx(published, rel=0.0005)


@pytest.mark.parametrize("published,items", [
    # J&J 2025: short-term borrowings already include the 2,000 current portion
    (47_933, {"debt_noncurrent": 39_438, "debt_current": 2_000, "short_term_borrowings": 8_495,
              "debt_current_total": 8_500, "debt_total": 41_438}),
    # Coca-Cola 2024: commercial paper and other short-term borrowings
    (44_522, {"debt_noncurrent": 42_375, "debt_current": 648, "commercial_paper": 1_139,
              "other_short_term_borrowings": 360}),
])
def test_published_totals_us_companies(published, items):
    assert total(debt(us=True, **items)) == pytest.approx(published, rel=0.0005)


@pytest.mark.parametrize("reason,items", [
    # Airbus 2025: 14,249 published, 5,809 in the tags that are recognised
    ("LongtermFinancingLiabilities", {
        "other_fin_liab_noncurrent": 4_809, "other_fin_liab_current": 1_000,
        "debt_other_tags": (9_063, "airbus:LongtermFinancingLiabilities")}),
    # Huhtamäki 2025: 1,583.9 published
    ("InterestBearing", {
        "short_term_borrowings": 95.5,
        "debt_other_tags": (1_319.9, "huh:NoncurrentInterestBearingLiabilities")}),
    # Volvo 2025: its other loans are not tagged at all
    ("only bonds", {"bonds_noncurrent": 82_620, "bonds_current": 64_960}),
    # Ahold Delhaize 2025: 18,404 published, leases inside other financial liabilities
    ("leases may be hidden", {
        "debt_noncurrent": 4_577, "other_fin_liab_noncurrent": 10_733,
        "other_fin_liab_current": 3_582}),
])
def test_incomplete_debt_is_not_summed(reason, items):
    d = debt(**items)
    assert d.status == INCOMPLETE and d.components == {}
    assert reason in d.problem


def test_small_unmapped_debt_is_only_noted():
    d = debt(debt_noncurrent=2_030.5, short_term_borrowings=62.4, lease_noncurrent=582.3,
             lease_current=33.0, debt_other_tags=(91.2, "vopak:BankOverdrafts"))
    assert total(d) == pytest.approx(2_708.2)
    assert "vopak:BankOverdrafts" in d.notes[0]


def test_lines_by_kind_are_added_unless_they_break_down_the_total():
    # CIRSA 2025 shows bonds and other borrowings on separate lines
    d = debt(bonds_noncurrent=1_805.7, debt_noncurrent=32.1, bonds_current=16.9,
             short_term_borrowings=64.4)
    assert total(d) == pytest.approx(1_919.1)
    assert total(debt(debt_noncurrent=900, bonds_noncurrent=600, loans_noncurrent=300)) == 900
    # SEC filings tag the notes, where the kinds are a breakdown
    d = ifrs_at_sec(debt_noncurrent=900, bonds_noncurrent=600)
    assert total(d) == 900
    assert "of non-current loans and bonds is not added" in d.notes[0]


# TSMC 2024: the bonds are larger than the borrowings of the same side, so they are not in them
def test_bonds_larger_than_the_borrowings_are_a_line_of_their_own():
    d = ifrs_at_sec(bonds_noncurrent=926_604, debt_noncurrent=31_824, bonds_current=57_148,
                    debt_current=59_858, lease_noncurrent=28_755, lease_current=3_049)
    assert total(d) == 1_050_090


def test_leases_are_not_added_to_total_financial_liabilities_of_sec_filers():
    d = ifrs_at_sec(fin_liab_noncurrent=500, fin_liab_current=300, lease_noncurrent=80,
                    lease_current=20)
    assert total(d) == 800


@pytest.mark.parametrize("room,published", [
    ({"lease_room_noncurrent": 0.1, "lease_room_current": 0.0}, 810.9),  # Nokian Tyres 2025
    ({"lease_room_noncurrent": 73.8, "lease_room_current": 40.2}, 924.9),  # lines of their own
    ({"lease_room_noncurrent": 0.1, "lease_room_current": 900}, 810.9),  # one side shows it
    ({"lease_room_noncurrent": 40, "lease_room_current": 900}, 810.9),  # no room for 73.7
    ({"lease_room_noncurrent": -200, "lease_room_current": 900}, None),
    ({"lease_room_noncurrent": 0.1, "lease_room_current": 40.2}, None),  # they contradict
    ({}, None),
])
@pytest.mark.parametrize("kind", ["fin_liab", "other_fin_liab"])
def test_whether_financial_liabilities_include_the_leases(kind, room, published):
    d = debt(**{f"{kind}_noncurrent": 718.2, f"{kind}_current": 92.7},
             lease_noncurrent=73.7, lease_current=40.3, **room)
    if published is None:
        assert d.status == INCOMPLETE and "do not show whether" in d.problem
    else:
        assert total(d) == pytest.approx(published)


def test_leases_in_one_amount():
    d = debt(fin_liab_noncurrent=500, fin_liab_current=300, lease_total=100,
             lease_room_noncurrent=80, lease_room_current=21)
    assert total(d) == 900


# Novo Nordisk 2025: borrowings of 130,958, of which leases 8,572 and bonds 121,074. One line is
# tagged both as current borrowings and as the current part of non-current ones.
def test_borrowings_that_include_leases_and_bonds():
    lines = {"debt_noncurrent": 118_941, "debt_current": 12_017, "short_term_borrowings": 12_017,
             "debt_total": 130_958, "debt_other_tags": (121_074, "ifrs-full:BondsIssued")}
    assert total(ifrs_at_sec(**lines, lease_inside=8_572)) == 130_958
    leases = {"lease_noncurrent": 7_236, "lease_current": 1_336}
    assert total(ifrs_at_sec(**lines, **leases)) == 130_958 + 8_572


def test_leases_are_added_to_borrowings():
    assert total(debt(debt_noncurrent=500, lease_noncurrent=80)) == 580


def test_total_long_term_debt_when_the_split_is_incomplete():
    d = debt(us=True, debt_current=60, debt_total=610, commercial_paper=25)
    assert total(d) == 635


def test_current_total_already_includes_short_term_borrowings():
    assert total(debt(debt_noncurrent=500, debt_current_total=100, short_term_borrowings=40)) == 600
    d = debt(debt_noncurrent=500, debt_current_total=100, short_term_borrowings=140)
    assert d.status == INCOMPLETE


def test_current_debt_cannot_exceed_current_liabilities():
    d = debt(debt_noncurrent=500, debt_current_total=900, current_liabilities=800)
    assert d.status == INCOMPLETE


def test_the_filing_with_complete_debt_is_chosen():
    # KONE 2022: its own report tags part of the loans with a KONE tag, the next one does not
    own = debt(other_fin_liab_noncurrent=417.9, other_fin_liab_current=9.9,
               debt_other_tags=(106.1, "KONE:CurrentPortionOfNonCurrentLoans"))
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
    notes = (5_000e6, "us-gaap:SeniorLongTermNotes")
    assert debt(us=True, short_term_borrowings=100e6, debt_other_tags=notes).status == INCOMPLETE
    assert debt(us=True, debt_noncurrent=500e6, debt_other_tags=notes).status == INCOMPLETE
    # a part of the total, as usual in the notes to the accounts
    d = debt(us=True, debt_noncurrent=6_000e6, debt_current=100e6, debt_other_tags=notes)
    assert total(d) == 6_100e6
    assert d.notes[0].startswith("5,000.0 million tagged us-gaap:SeniorLongTermNotes is not counted")


# Coca-Cola's loans and notes payable of 2025: commercial paper and other borrowings
def test_a_total_of_the_short_term_debt_needs_no_note():
    d = debt(us=True, debt_noncurrent=42_119e6, commercial_paper=1_495e6,
             other_short_term_borrowings=56e6,
             debt_other_tags=(1_551e6, "us-gaap:NotesAndLoansPayable"))
    assert total(d) == 43_670e6 and d.notes == []


def test_us_finance_leases_are_noted():
    d = debt(us=True, debt_noncurrent=500e6, debt_current=1e6, finance_lease_noncurrent=40e6)
    assert total(d) == 501e6
    assert "Finance leases of 40.0 million are not added" in d.notes[0]


# Johnson & Johnson tags short-term borrowings, which include the current part of the long-term
# debt, and the same amount as "$2.6 billion" in the notes
def test_a_rounded_total_from_the_notes_is_not_new_debt():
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


# T-Mobile 2025, and 2021 with loans from its parent company of 3,739 on a line of their own
@pytest.mark.parametrize("published, items", [
    (86_282, {"debt_noncurrent": 81_147, "debt_total": 86_282, "short_term_borrowings": 5_135}),
    (74_193, {"debt_noncurrent": 67_076, "debt_current": 3_378, "debt_total": 74_193,
              "short_term_borrowings": 3_378}),
])
def test_a_current_portion_tagged_as_short_term_borrowings_counts_once(published, items):
    d = debt(us=True, **items)
    assert total(d) == published
    assert any("tagged total is used" in note for note in d.notes) == ("debt_current" in items)


def test_current_debt_with_two_tags_counts_once():
    # AMD 2025
    assert total(debt(us=True, debt_noncurrent=2_348, debt_current=874,
                      short_term_borrowings=874)) == 3_222
    # two equal lines, both in the tagged totals
    lines = {"debt_noncurrent": 2_000, "debt_current": 500, "short_term_borrowings": 500}
    for one, both in (({"debt_current_total": 500}, {"debt_current_total": 1_000}),
                      ({"debt_total": 2_500}, {"debt_total": 3_000})):
        assert total(debt(us=True, **lines, **one)) == 2_500
        assert total(debt(us=True, **lines, **both)) == 3_000
        assert not debt(us=True, **lines, **one).notes
    assert any("counted once" in note for note in debt(us=True, **lines).notes)
    # Duke Energy 2018: two lines that are almost equal
    assert total(debt(us=True, debt_noncurrent=51_123, debt_current=3_406, debt_total=54_529,
                      short_term_borrowings=3_410)) == 57_939


def test_short_term_borrowings_outside_the_total_are_added():
    assert total(debt(us=True, debt_noncurrent=900, debt_total=1_000,
                      short_term_borrowings=250)) == 1_250
