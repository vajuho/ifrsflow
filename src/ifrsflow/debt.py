"""Interest-bearing debt: which tagged amounts count, and whether they are all of it.

Companies tag their debt in very different ways: one total per side of the balance
sheet, bonds and loans on separate lines, or only as "financial liabilities". Some
use tags of their own, which cannot be mapped. A sum of whatever happens to be
recognised would look fine and be far too low, so `evaluate` either returns the
amounts that make up the whole debt, or the reason why the total is unknown.

All amounts come from one filing, because a company may tag the same debt
differently from one year's report to the next.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Borrowings of one side (non-current or current) by kind, shown on separate lines
KINDS = ("loans", "bonds", "other_borrowings")
DEBT_ITEMS = (
    "debt_noncurrent", "debt_current", "debt_current_total", "debt_total",
    "short_term_borrowings", "commercial_paper", "other_short_term_borrowings",
    *(f"{kind}_{side}" for kind in KINDS for side in ("noncurrent", "current")),
    "fin_liab_noncurrent", "fin_liab_current",
    "other_fin_liab_noncurrent", "other_fin_liab_current",
    "lease_noncurrent", "lease_current", "lease_total",
    "finance_lease_noncurrent", "finance_lease_current", "debt_other_tags",
)
# Unmapped debt above this share of the recognised debt makes the total incomplete.
MATERIAL = 0.05
ROUNDING = 0.005

COMPLETE, INCOMPLETE, SHORT_TERM_ONLY, LEASES_ONLY = 3, 2, 1, 0


@dataclass
class Debt:
    """The debt of one period in one filing. `components` add up to the total."""
    status: int
    components: dict[str, float] = field(default_factory=dict)
    problem: str | None = None       # why there is no total
    notes: list[str] = field(default_factory=list)


class _Unknown(Exception):
    """The side's debt cannot be determined; the message says why."""


def _side(x: dict[str, float], base: dict[str, float], side: str,
          notes_tagged: bool) -> dict[str, float]:
    """The borrowings of one side. `base` holds its total borrowings, if tagged."""
    kinds = {k: x[k] for k in (f"{kind}_{side}" for kind in KINDS) if k in x}
    if base:
        total, parts = sum(base.values()), sum(kinds.values())
        # SEC filings tag the notes too, where the kinds are a breakdown of the total.
        # ESEF filings tag only the statements, where they are lines of their own,
        # unless they add up to the total.
        if notes_tagged or not parts or abs(total - parts) <= ROUNDING * abs(total):
            return base
        return {**base, **kinds}
    if f"fin_liab_{side}" in x:
        return {**kinds, f"fin_liab_{side}": x[f"fin_liab_{side}"]}
    if kinds:
        if set(kinds) == {f"bonds_{side}"} and kinds[f"bonds_{side}"]:
            raise _Unknown("only bonds are tagged, so other loans may be missing")
        return kinds
    if f"other_fin_liab_{side}" in x:  # KONE 2021-2023 tags its loans this way
        return {f"other_fin_liab_{side}": x[f"other_fin_liab_{side}"]}
    return {}


def _exact_match(total: float, parts: dict[str, float]) -> dict[str, float] | None:
    """The parts that a total given as a round number stands for. Johnson & Johnson tags
    short-term borrowings of 2,631 million, and in the notes "$2.6 billion" as the total."""
    digits = str(int(abs(total)))
    unit = 10 ** (len(digits) - len(digits.rstrip("0")))
    tolerance = min(unit / 2, MATERIAL * abs(total))
    options = [parts, *({k: v} for k, v in parts.items())]
    best = min(options, key=lambda p: abs(sum(p.values()) - total))
    return best if 0 < abs(sum(best.values()) - total) <= tolerance else None


def _current_base(x: dict[str, float], us_gaap: bool) -> dict[str, float]:
    """Total current borrowings, else the current portion of long-term borrowings plus
    short-term borrowings (which already include any commercial paper)."""
    parts = {k: x[k] for k in ("debt_current", "short_term_borrowings") if k in x}
    if "short_term_borrowings" not in x:
        parts |= {k: x[k] for k in ("commercial_paper", "other_short_term_borrowings") if k in x}
    total = x.get("debt_current_total")
    if total is None:
        return parts
    exact = _exact_match(total, parts)
    if exact:
        return exact
    if total >= max(parts.values(), default=0.0) * (1 - ROUNDING):
        return {"debt_current_total": total}
    if us_gaap:  # DebtCurrent is sometimes used for one kind of current debt only
        return parts
    raise _Unknown("the tagged total of current borrowings is smaller than one of its parts")


def evaluate(items: dict[str, tuple[float, str]], *, notes_tagged: bool,
             current_liabilities: float | None = None) -> Debt | None:
    """The debt of one period from one filing's tagged items ({item: (value, tag)}), or
    None if nothing about debt is tagged. `notes_tagged`: the filing also tags the notes
    to the accounts (SEC filings do, ESEF filings tag only the statements)."""
    x = {k: v for k, (v, _) in items.items() if k in DEBT_ITEMS}
    if not x:
        return None
    try:
        return _evaluate(x, items, notes_tagged, current_liabilities)
    except _Unknown as exc:
        return Debt(INCOMPLETE, problem=str(exc))


def _evaluate(x, items, notes_tagged, current_liabilities) -> Debt:
    us_gaap = any(tag.startswith("us-gaap:") for _, tag in items.values())
    notes: list[str] = []

    current = _side(x, _current_base(x, us_gaap), "current", notes_tagged)
    base = {"debt_noncurrent": x["debt_noncurrent"]} if "debt_noncurrent" in x else {}
    split = base and ("debt_current" in x or "debt_current_total" in x)
    if "debt_total" in x and not split:
        # the total includes the current portion, so only short-term debt is added
        noncurrent = {"debt_total": x["debt_total"]}
        current = {k: x[k] for k in ("short_term_borrowings", "commercial_paper",
                                     "other_short_term_borrowings") if k in x} if us_gaap else {}
        if "short_term_borrowings" in current:
            current = {"short_term_borrowings": current["short_term_borrowings"]}
    else:
        noncurrent = _side(x, base, "noncurrent", notes_tagged)
    borrowings = {**noncurrent, **current}

    leases = {k: x[k] for k in ("lease_noncurrent", "lease_current") if k in x}
    if not leases and "lease_total" in x:
        leases = {"lease_total": x["lease_total"]}
    if leases and notes_tagged and {"fin_liab_noncurrent", "fin_liab_current"} & set(borrowings):
        leases = {}
        notes.append("Lease liabilities are not added: total financial liabilities, which "
                     "normally include them, are used as the debt.")
    if not leases:
        _check_hidden_leases(x, noncurrent, current)

    components = {**borrowings, **leases}
    if "debt_other_tags" in x:
        value, tag = items["debt_other_tags"]
        total = abs(sum(components.values()))
        # in SEC filings one kind of debt is usually a part of the total long-term debt
        included = us_gaap and noncurrent and abs(value) <= total * (1 + MATERIAL)
        if abs(value) > MATERIAL * total and not included:
            raise _Unknown(f"debt is tagged with a tag that is not mapped ({tag})")
        if not included:
            notes.append(f"Not counted as debt: {value / 1e6:,.1f} million tagged {tag}.")
    current_sum = sum(current.values()) + leases.get("lease_current", 0.0)
    if current_liabilities and current_sum > current_liabilities * (1 + ROUNDING):
        raise _Unknown("the tagged current debt exceeds the current liabilities")

    finance_leases = sum(x.get(f"finance_lease_{side}", 0) for side in ("noncurrent", "current"))
    if finance_leases:
        notes.append(f"Finance leases of {finance_leases / 1e6:,.1f} million are not added, because "
                     "US companies may already include them in the debt they tag.")

    if not borrowings:
        return Debt(LEASES_ONLY, components, notes=[*notes, "Only lease liabilities are tagged."])
    status = COMPLETE if noncurrent else SHORT_TERM_ONLY
    return Debt(status, components, notes=notes)


def _check_hidden_leases(x, noncurrent, current) -> None:
    """Ahold Delhaize reports its leases inside "other financial liabilities"."""
    for side, borrowings in (("noncurrent", noncurrent), ("current", current)):
        other = x.get(f"other_fin_liab_{side}")
        if other and borrowings and f"other_fin_liab_{side}" not in borrowings \
                and other > sum(borrowings.values()):
            raise _Unknown("other financial liabilities exceed the borrowings and no lease "
                           "liabilities are tagged, so leases may be hidden in them")


def choose(candidates: list[Debt]) -> Debt | None:
    """The best evaluation of one period; `candidates` in order of preference
    (latest filing first)."""
    return max(candidates, key=lambda d: d.status, default=None)


def drop_partial_years(by_year: dict[int, Debt]) -> dict[int, Debt]:
    """A year with only short-term debt or leases is incomplete when the company tags
    long-term borrowings in other years: part of the debt would look like all of it."""
    if not any(d.status == COMPLETE for d in by_year.values()):
        return by_year
    return {fy: d if d.status in (COMPLETE, INCOMPLETE) else Debt(
                INCOMPLETE, problem="no long-term borrowings are tagged this year, unlike in "
                                    "other years")
            for fy, d in by_year.items()}
