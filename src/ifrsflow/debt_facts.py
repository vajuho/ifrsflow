from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import replace
from datetime import date

from ifrsflow.models import Fact
from ifrsflow.tags import (
    DEBT_DRAWN,
    DEBT_MATURITIES,
    DEBT_PRINCIPAL,
    DEBT_WITH_LEASES,
    EDGAR_INTERIM_FORMS,
    FINANCE_LEASES,
    FINANCING_LIABILITIES,
    IN_BORROWINGS,
    ITEMS,
    LARGER_TOTAL,
    LEASE_ROOM,
    LIABILITY_LINES,
    MATURITIES,
    MAYBE_IN_DEBT,
    NOT_IN_DEBT,
    ONLY_DEBT,
    SHORT_TERM_FLOWS,
    TOTAL_DEBT,
    US_DEBT_LINES,
    WITHOUT_CURRENT,
)

LEASES = {f"ifrs-full:{tag}" for tag in (
    "LeaseLiabilities", "NoncurrentLeaseLiabilities", "CurrentLeaseLiabilities")}
CONVERTIBLE_NOTES = ("us-gaap:ConvertibleLongTermNotesPayable",
                     "us-gaap:ConvertibleNotesPayableCurrent")


# "Loans and notes payable" can be all short-term borrowings or a part of them. They are all, if
# the amounts always equal the short-term borrowings that another report shows for the same date.
def short_term_debt_tags(facts: list[Fact]) -> set[str]:
    lines: dict[tuple[str, date], dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f.start is None:
            lines[f.filing_id, f.end][f.tag] = f.value
    known: dict[date, set[float]] = defaultdict(set)
    for (_, end), x in lines.items():
        if "us-gaap:ShortTermBorrowings" in x:
            known[end].add(x["us-gaap:ShortTermBorrowings"])
        if {"us-gaap:CommercialPaper", "us-gaap:OtherShortTermBorrowings"} <= x.keys():
            known[end].add(x["us-gaap:CommercialPaper"] + x["us-gaap:OtherShortTermBorrowings"])
    found = set()
    for tag in ("us-gaap:NotesAndLoansPayable", "us-gaap:NotesAndLoansPayableCurrent"):
        equal = [known[end] == {x[tag]} for (_, end), x in lines.items()
                 if x.get(tag) and end in known]
        if equal and all(equal):
            found.add(tag)
    return found


# US companies tag finance leases in the notes. In some companies the debt includes them, which a
# tag for debt "and capital leases" shows, or a current part of the debt that equals theirs. They
# get a tag of their own if the principal of the debt alone is as large as the debt. Alphabet has
# changed its way, so the closest reports before and after decide for one that shows neither.
def check_finance_leases(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f.start is None:
            reports[f.filing_id, f.end][f.tag] = f.value
    apart: dict[date, bool] = {}
    for (_, end), x in reports.items():
        if not any(tag.startswith(FINANCE_LEASES) for tag in x):
            continue
        noncurrent, current = (x.get(f"us-gaap:LongTermDebt{side}", 0.0)
                               for side in ("Noncurrent", "Current"))
        # WEC uses the tag "with capital leases" for exactly what it has to repay in a year
        repaid = x.get(f"{MATURITIES}InNextTwelveMonths")
        with_leases = {tag for tag in DEBT_WITH_LEASES & x.keys() if x[tag] != repaid}
        if with_leases or current and current == x.get(f"{FINANCE_LEASES}Current"):
            apart[end] = False
            continue
        debt = max(noncurrent + current, x.get("us-gaap:LongTermDebt", 0.0))
        principal = max(x.get(DEBT_PRINCIPAL, 0.0), sum(x.get(tag, 0.0) for tag in DEBT_MATURITIES))
        if 0 < debt <= principal:
            apart.setdefault(end, True)

    def is_apart(day: date) -> bool:
        closest = {max((d for d in apart if d <= day), default=None),
                   min((d for d in apart if d >= day), default=None)} - {None}
        return bool(closest) and all(apart[d] for d in closest)

    return [replace(f, tag=f"{f.tag} {NOT_IN_DEBT}")
            if f.tag.startswith(FINANCE_LEASES) and is_apart(f.end) else f for f in facts]


# LongTermDebt can be with or without the current portion, and even one kind of debt only
def check_debt(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f.start is None:
            reports[f.filing_id, f.end, f.unit][f.tag] = f.value
    noncurrent, current, total = (
        [t for t in ITEMS[item][1] if t.startswith("us-gaap:") and "(" not in t]
        for item in ("debt_noncurrent", "debt_current", "debt_total"))
    current += ["us-gaap:DebtCurrent", "us-gaap:ShortTermBorrowings"]
    paper, portion = "us-gaap:CommercialPaper", "us-gaap:LongTermDebtCurrent"
    new_tags: dict[tuple, dict[str, str | None]] = {}
    for key, x in reports.items():
        if "us-gaap:Assets" not in x:  # Berkshire's bonds in euros
            continue
        long_term, short_term = (max((x.get(t, 0.0) for t in tags), default=0.0)
                                 for tags in (noncurrent + total, current))
        everything = max(TOTAL_DEBT, key=lambda t: x.get(t, 0.0))
        whole = x.get("us-gaap:LongTermDebt", 0.0)
        kinds = {t: value for t, value in x.items()
                 if t in US_DEBT_LINES and t not in TOTAL_DEBT}
        principal = max(x.get(DEBT_PRINCIPAL, 0.0), sum(x.get(t, 0.0) for t in DEBT_MATURITIES))
        if not short_term and x.get(everything, 0.0) > 1.01 * long_term:
            new_tags[key] = {everything: f"{everything} {LARGER_TOTAL}",
                             **dict.fromkeys(noncurrent + total)}
        elif not long_term and "us-gaap:ConvertibleDebtNoncurrent" in x:
            new_tags[key] = {t: f"{t} {ONLY_DEBT}" for t in (
                "us-gaap:ConvertibleDebtNoncurrent", "us-gaap:ConvertibleDebtCurrent")}
        elif not long_term and not any(kinds[t] for t in kinds.keys() - set(CONVERTIBLE_NOTES)):
            new_tags[key] = {t: f"{t} {ONLY_DEBT}" for t in CONVERTIBLE_NOTES}
        elif 0 < x.get(paper, 0.0) <= x.get(portion, 0.0) <= 1.05 * x.get(paper, 0.0):
            new_tags[key] = {paper: None}  # Grainger: 225 of the 227 that is due in a year
        elif whole and not any(x.get(t) for t in noncurrent):
            if whole + 0.9 * (x.get("us-gaap:DebtCurrent") or math.inf) <= principal:
                new_tags[key] = {"us-gaap:LongTermDebt": WITHOUT_CURRENT}
            elif whole in kinds.values() and any(
                    0.05 * whole < value < 0.9 * whole for value in kinds.values()):
                new_tags[key] = {"us-gaap:LongTermDebt": None}  # Realty Income's notes, 2016
    return _retagged(facts, new_tags)


# Robinhood tags what it has borrowed and repaid, but not the short-term debt that is left
def add_debt_drawn(facts: list[Fact]) -> list[Fact]:
    short_term = {"us-gaap:DebtCurrent", *(
        tag for item in ("short_term_borrowings", "commercial_paper", "other_short_term_borrowings")
        for tag in ITEMS[item][1])}
    tagged = {(f.filing_id, f.end) for f in facts if f.tag in short_term}
    drawn: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start and f.tag in SHORT_TERM_FLOWS:
            drawn[f.filing_id, f.start, f.end][f.tag] = f
    longest: dict[tuple, Fact] = {}
    for (filing, start, end), flows in sorted(drawn.items(), key=lambda x: x[0][1], reverse=True):
        left = sum(SHORT_TERM_FLOWS[tag] * f.value for tag, f in flows.items())
        if len(flows) == 2 and left > 0 and (filing, end) not in tagged:
            longest[filing, end] = replace(next(iter(flows.values())), tag=DEBT_DRAWN, start=None,
                                           value=left)
    return facts + list(longest.values())


# "Borrowings" is not always all of the debt in the reports of IFRS companies
def check_borrowings(facts: list[Fact]) -> list[Fact]:
    whole, longterm, shortterm, paper = (f"ifrs-full:{tag}" for tag in (
        "Borrowings", "LongtermBorrowings", "ShorttermBorrowings", "CommercialPapersIssued"))
    reports = _balances(facts)
    new_tags: dict[tuple, dict[str, str | None]] = {}
    for key, x in reports.items():
        total = x.get(whole)
        if not total:
            continue
        noncurrent = [x[tag] for tag in (
            "ifrs-full:NoncurrentFinancialLiabilities",
            "ifrs-full:OtherNoncurrentFinancialLiabilities") if tag in x]
        due = x.get("ifrs-full:CurrentPortionOfLongtermBorrowings", 0.0)
        if total == x.get("ifrs-full:BondsIssued") and any(v > 0.5 * total for v in noncurrent):
            new_tags[key] = {whole: None}  # Unilever's bonds
        elif total == x.get("ifrs-full:NetDebt"):
            new_tags[key] = {whole: None}  # GSK
        elif longterm in x and x[longterm] + x.get(shortterm, 0.0) > 1.005 * total:
            new_tags[key] = {whole: None}
        elif any(abs(total - due - v) <= 0.005 * total for v in noncurrent):
            # Novartis: long-term debt and what is due of it in a year
            new_tags[key] = {tag: f"{tag} {NOT_IN_DEBT}" for tag in (shortterm, paper)}
    return _retagged(facts, new_tags)


def _balances(facts: list[Fact]) -> dict[tuple, dict[str, float]]:
    reports: dict[tuple, dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f.start is None:
            reports[f.filing_id, f.end, f.unit][f.tag] = f.value
    return reports


def _retagged(facts: list[Fact], new_tags: dict[tuple, dict[str, str | None]]) -> list[Fact]:
    checked = []
    for f in facts:
        tag = new_tags.get((f.filing_id, f.end, f.unit), {}).get(f.tag, f.tag)
        if tag and f.start is None:
            checked.append(replace(f, tag=tag) if tag != f.tag else f)
        elif f.start:
            checked.append(f)
    return checked


# Finds out if the borrowings of an IFRS company at the SEC include its leases. ESEF reports have the
# lines of the balance sheet only, so debt.py decides about them.
def check_leases(facts: list[Fact]) -> list[Fact]:
    reports = {key: x for key, x in _balances(facts).items() if LEASES & x.keys()}
    if not reports:
        return facts
    inside: dict[date, bool] = {}
    for (_, end, _), x in reports.items():
        shown = _leases_shown_inside(x)
        if shown is not None:
            inside[end] = shown
    always = None if inside else _leases_always_inside(facts)

    def place(key: tuple) -> str | None:
        days = [day for day in inside if day <= key[1]] or list(inside)
        if days:
            answer = inside[min(days, key=lambda day: abs(day - key[1]))]
        elif always is not None:
            answer = always
        else:
            room = _lease_room(reports[key], "noncurrent")
            answer = None if room is None or room < 0.98 else False
        return {True: IN_BORROWINGS, False: "", None: MAYBE_IN_DEBT}[answer]

    places = {key: place(key) for key in reports}
    return _retagged(facts, {key: {tag: f"{tag} {where}" for tag in LEASES}
                             for key, where in places.items() if where})


# The other lines leave exactly the leases of the liabilities, or nothing at all. Or the total of
# all financing, which must include the leases, is the borrowings with or without them.
def _leases_shown_inside(x: dict[str, float]) -> bool | None:
    rooms = [_lease_room(x, side) for side in LIABILITY_LINES]
    for value, answer in ((1.0, False), (0.0, True)):
        if any(room is not None and abs(room - value) <= 0.02 for room in rooms):
            return answer
    leases = _leases(x)
    noncurrent, current = (next((x[f"ifrs-full:{tag}"] for tag in tags if f"ifrs-full:{tag}" in x),
                                None) for tags in (
        ("NoncurrentPortionOfNoncurrentBorrowings", "LongtermBorrowings"),
        ("CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings", "ShorttermBorrowings")))
    if not leases or noncurrent is None or current is None:
        return None
    borrowings = noncurrent + current
    if FINANCING_LIABILITIES in x:
        more = (x[FINANCING_LIABILITIES] - borrowings) / leases
        if abs(more) <= 0.02 or 0.9 <= more <= 1.25:
            return more < 0.5
    more = (x.get("ifrs-full:Borrowings", 0.0) - borrowings) / leases
    return False if 0.98 <= more <= 1.02 else None


def _leases(x: dict[str, float]) -> float:
    total, *sides = (x.get(f"ifrs-full:{tag}", 0.0) for tag in (
        "LeaseLiabilities", "NoncurrentLeaseLiabilities", "CurrentLeaseLiabilities"))
    return sum(sides) or total


# Leases with a line of their own are tagged by side, also in the interim reports that show the
# balance sheet. Vodafone and BAT never tag the sides, TotalEnergies only in its annual notes.
def _leases_always_inside(facts: list[Fact]) -> bool | None:
    sides = LEASES - {"ifrs-full:LeaseLiabilities"}
    by_side = {f.filing_id for f in facts if f.tag in sides and f.value}
    if not by_side:
        return True
    first = min(f.end for f in facts if f.tag in LEASES and f.value)
    interim = {f.filing_id for f in facts if f.tag == "ifrs-full:LongtermBorrowings" and f.value
               and f.form in EDGAR_INTERIM_FORMS and f.end > first}
    return True if len(interim) > 1 and not interim & by_side else None


# What the other lines leave of the liabilities of one side, as a share of the leases
def _lease_room(x: dict[str, float], side: str) -> float | None:
    lease = x.get(f"ifrs-full:{side.capitalize()}LeaseLiabilities")
    total, *others = LIABILITY_LINES[side]
    lines = _without_notes({tag: x[tag] for tag in others if tag in x})
    if not lease or total not in x or not any("Borrowings" in tag or "Financial" in tag
                                              for tag in lines):
        return None
    return (x[total] - sum(lines.values())) / lease


# SEC filings tag the kinds of borrowings and provisions in the notes too, so only the largest total
# of them counts
def _without_notes(lines: dict[str, float]) -> dict[str, float]:
    if "ifrs-full:NoncurrentProvisions" in lines:
        lines = {t: value for t, value in lines.items() if t != "ifrs-full:OtherLongtermProvisions"}
    borrowings = {t: value for t, value in lines.items() if "Borrowings" in t and "Other" not in t}
    if not borrowings:
        return lines
    largest = max(borrowings, key=borrowings.get)
    others = {t: value for t, value in lines.items() if not re.search("Loans|Bonds|Borrowings", t)}
    return {**others, largest: borrowings[largest]}


# What the known lines of an ESEF report leave of the liabilities. If it equals the leases, they are
# a line of their own; if nothing is left, they are inside the financial liabilities.
def add_lease_room(facts: list[Fact]) -> list[Fact]:
    reports: dict[tuple, dict[str, Fact]] = defaultdict(dict)
    for f in facts:
        if f.start is None:
            reports[f.filing_id, f.end, f.unit][f.tag] = f
    rooms = []
    for lines in reports.values():
        if not any("LeaseLiabilities" in tag for tag in lines):
            continue
        for side, (total, *others) in LIABILITY_LINES.items():
            found = {t: lines[t].value for t in others if t in lines}
            if total in lines and any("FinancialLiabilities" in t for t in found):
                room = lines[total].value - sum(found.values())
                rooms.append(replace(lines[total], tag=f"{LEASE_ROOM} {side}", value=room))
    return facts + rooms
