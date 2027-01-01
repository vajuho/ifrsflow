from __future__ import annotations

from dataclasses import dataclass, field

from ifrsflow.tags import MAYBE_IN_DEBT

# Borrowings of one side (non-current or current) by kind, shown on separate lines
KINDS = ("loans", "bonds", "other_borrowings")
SHORT_TERM = ("short_term_borrowings", "commercial_paper", "other_short_term_borrowings")
LEASE_ITEMS = ("lease_noncurrent", "lease_current", "lease_total")
DEBT_ITEMS = (
    "debt_noncurrent", "debt_current", "debt_current_total", "debt_total", *SHORT_TERM,
    *(f"{kind}_{side}" for kind in KINDS for side in ("noncurrent", "current")),
    "fin_liab_noncurrent", "fin_liab_current",
    "other_fin_liab_noncurrent", "other_fin_liab_current",
    *LEASE_ITEMS,
    "lease_room_noncurrent", "lease_room_current", "lease_inside",  # only for _separate_leases
    "finance_lease_noncurrent", "finance_lease_current", "finance_lease_total", "debt_other_tags",
)
MATERIAL = 0.05  # debt with an unknown tag, above this share of the rest: the total is not known
ROUNDING = 0.005

COMPLETE, INCOMPLETE, SHORT_TERM_ONLY, LEASES_ONLY = 3, 2, 1, 0


# The debt of one period in one filing. The components add up to the total.
@dataclass
class Debt:
    status: int
    components: dict[str, float] = field(default_factory=dict)
    problem: str | None = None       # why there is no total
    notes: list[str] = field(default_factory=list)
    unclear_leases: float = 0.0      # added, but the borrowings may already include them


# The message says why the debt cannot be determined
class _Unknown(Exception):
    pass


# The borrowings of one side, non-current or current. `base` has its total, if tagged.
def _side(x: dict[str, float], base: dict[str, float], side: str,
          notes_tagged: bool) -> dict[str, float]:
    kinds = {k: x[k] for k in (f"{kind}_{side}" for kind in KINDS) if k in x}
    if base:
        total, parts = sum(base.values()), sum(kinds.values())
        # SEC filings tag the notes too, where the kinds are a breakdown of the total, unless they
        # are larger than it (TSMC). In ESEF filings they are lines of their own, unless they add
        # up to the total.
        if not parts or parts <= total * (1 + ROUNDING) and (
                notes_tagged or parts >= total * (1 - ROUNDING)):
            return base
        return {**base, **kinds}
    if f"fin_liab_{side}" in x:
        # Unilever's bonds and loans of 2016-2021 are a breakdown in the notes
        if notes_tagged and sum(kinds.values()) <= x[f"fin_liab_{side}"] * (1 + ROUNDING):
            kinds = {}
        return {**kinds, f"fin_liab_{side}": x[f"fin_liab_{side}"]}
    if kinds:
        if set(kinds) == {f"bonds_{side}"} and kinds[f"bonds_{side}"]:
            raise _Unknown("only bonds are tagged, so other loans may be missing")
        return kinds
    if f"other_fin_liab_{side}" in x:  # KONE 2021-2023 tags its loans this way
        return {f"other_fin_liab_{side}": x[f"other_fin_liab_{side}"]}
    return {}


# Johnson & Johnson tags short-term borrowings of 2,631 million, and "$2.6 billion" in the notes.
# This finds the exact parts that such a round total stands for.
def _exact_match(total: float, parts: dict[str, float]) -> dict[str, float] | None:
    digits = str(int(abs(total)))
    unit = 10 ** (len(digits) - len(digits.rstrip("0")))
    tolerance = min(unit / 2, MATERIAL * abs(total))
    options = [parts, *({k: v} for k, v in parts.items())]
    best = min(options, key=lambda p: abs(sum(p.values()) - total))
    return best if 0 < abs(sum(best.values()) - total) <= tolerance else None


# The current debt by the tagged totals, if there are some
def _total_current(x: dict[str, float]) -> float | None:
    if "debt_total" in x and "debt_noncurrent" in x:
        return x.get("debt_current_total", x["debt_total"] - x["debt_noncurrent"])
    return x.get("debt_current_total")


# AMD and Intercontinental Exchange tag their current debt with both tags. Two lines can also be
# equal by chance: then a total has both.
def _is_one_line(x: dict[str, float], us_gaap: bool) -> bool:
    current, total = x.get("debt_current"), _total_current(x)
    if not us_gaap or not current or current != x.get("short_term_borrowings"):
        return False
    return total is None or abs(total - 2 * current) > ROUNDING * current


# ShortTermBorrowings already includes any commercial paper
def _current_base(x: dict[str, float], us_gaap: bool) -> dict[str, float]:
    parts = {k: x[k] for k in ("debt_current", "short_term_borrowings") if k in x}
    if _is_one_line(x, us_gaap):
        del parts["debt_current"]
    if "short_term_borrowings" not in x:
        parts |= {k: x[k] for k in ("commercial_paper", "other_short_term_borrowings") if k in x}
    total = x.get("debt_current_total")
    if total is None:
        # Novo Nordisk tags one line as both kinds of current borrowings
        whole = 0.0 if us_gaap else x.get("debt_total", 0.0) - x.get("debt_noncurrent", 0.0)
        return next(({k: v} for k, v in parts.items()
                     if v and abs(v - whole) <= ROUNDING * whole), parts)
    exact = _exact_match(total, parts)
    if exact:
        return exact
    if total >= max(parts.values(), default=0.0) * (1 - ROUNDING):
        return {"debt_current_total": total}
    if us_gaap:  # DebtCurrent is sometimes used for one kind of current debt only
        return parts
    raise _Unknown("the tagged total of current borrowings is smaller than one of its parts")


# Debt from the tagged items {item: (value, tag)} of one filing, None if there are none. SEC
# filings also tag the notes to the accounts (notes_tagged), ESEF filings only the statements.
def evaluate(items: dict[str, tuple[float, str]], *, notes_tagged: bool,
             current_liabilities: float | None = None) -> Debt | None:
    x = {k: v for k, (v, _) in items.items() if k in DEBT_ITEMS}
    if all(k.startswith(("finance_lease", "lease_room", "lease_inside")) for k in x):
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
    # T-Mobile tags the current portion as short-term borrowings
    portion = x.get("debt_total", 0.0) - x.get("debt_noncurrent", 0.0)
    split = base and ("debt_current" in x or "debt_current_total" in x
                      or us_gaap and portion and portion == x.get("short_term_borrowings"))
    lines = sum({**base, **current}.values())
    if base and _is_one_line(x, us_gaap) and x.get("debt_total", 0.0) > (1 + MATERIAL) * lines:
        noncurrent, current = {"debt_total": x["debt_total"]}, {}
        notes.append(f"The tagged total is used. It is {(x['debt_total'] - lines) / 1e6:,.1f} million "
                     "larger than the lines for non-current and current debt, which can leave out "
                     "loans from related parties.")
    elif "debt_total" in x and not split:
        # The total includes the current portion, so only short-term debt is added. IFRS companies
        # have it in the total too, unless debt_facts.check_borrowings has shown that it is outside.
        noncurrent = {"debt_total": x["debt_total"]}
        current = {k: x[k] for k in SHORT_TERM
                   if k in x and (us_gaap or k != "short_term_borrowings")}
        if "short_term_borrowings" in current:
            current = {"short_term_borrowings": current["short_term_borrowings"]}
    else:
        noncurrent = _side(x, base, "noncurrent", notes_tagged)
    total = _total_current(x)
    if "short_term_borrowings" in current and _is_one_line(x, us_gaap) and (
            total is None or abs(total - x["debt_current"]) > ROUNDING * total):
        notes.append(f"{x['debt_current'] / 1e6:,.1f} million is tagged both as current debt and as "
                     "short-term borrowings. It is counted once.")
    borrowings = {**noncurrent, **current}
    if any(k.startswith("other_fin_liab") for k in borrowings):  # CD Projekt
        notes.append("No borrowings are tagged, so other financial liabilities are counted. They "
                     "can include derivatives and unpaid purchase prices, which are no loans.")

    if notes_tagged and "debt_total" not in x:
        for side, counted in (("noncurrent", noncurrent), ("current", current)):
            parts = sum(x.get(f"{kind}_{side}", 0.0) for kind in KINDS)
            if counted and parts and not any(k.startswith(KINDS) for k in counted):
                notes.append(f"{parts / 1e6:,.1f} million of {side.replace('non', 'non-')} loans and "
                             "bonds is not added, because it is normally a part of the borrowings "
                             "that are counted.")

    leases = _separate_leases(x, borrowings, notes_tagged, notes)
    unclear = sum(value for k, value in leases.items() if items[k][1].endswith(MAYBE_IN_DEBT))
    if unclear and borrowings:
        notes.append(f"Lease liabilities of {unclear / 1e6:,.1f} million are added, but the reports "
                     "do not show if the borrowings already include them.")
    if not leases and "lease_inside" not in x:
        _check_hidden_leases(x, noncurrent, {} if "debt_total" in noncurrent else current)

    components = {**borrowings, **leases}
    if "debt_other_tags" in x:
        value, tag = items["debt_other_tags"]
        total = abs(sum(components.values()))
        # in SEC filings one kind of debt is usually a part of the total long-term debt
        included = notes_tagged and noncurrent and abs(value) <= total * (1 + MATERIAL)
        if abs(value) > MATERIAL * total and not included:
            raise _Unknown(f"debt is tagged with a tag that is not mapped ({tag})")
        if not included:
            notes.append(f"Not counted as debt: {value / 1e6:,.1f} million tagged {tag}.")
        elif value > (1 + ROUNDING) * sum(x[k] for k in SHORT_TERM if k in components):
            notes.append(f"{value / 1e6:,.1f} million tagged {tag} is not counted separately, "
                         "because it is normally a part of the debt that is counted.")
    current_sum = sum(current.values()) + leases.get("lease_current", 0.0)
    if current_liabilities and current_sum > current_liabilities * (1 + ROUNDING):
        raise _Unknown("the tagged current debt exceeds the current liabilities")

    finance_leases = (sum(x.get(f"finance_lease_{side}", 0) for side in ("noncurrent", "current"))
                      or x.get("finance_lease_total"))
    if finance_leases:
        notes.append(f"Finance leases of {finance_leases / 1e6:,.1f} million are not added, because "
                     "the debt the company tags includes them or may include them. If it does "
                     "not, the debt is higher by as much.")

    if not borrowings:
        return Debt(LEASES_ONLY, components, notes=[*notes, "Only lease liabilities are tagged."])
    status = COMPLETE if noncurrent else SHORT_TERM_ONLY
    return Debt(status, components, notes=notes, unclear_leases=unclear)


# The leases to add to the borrowings, or none if the borrowings include them
def _separate_leases(x: dict[str, float], borrowings: dict[str, float], notes_tagged: bool,
                     notes: list[str]) -> dict[str, float]:
    leases = {k: x[k] for k in ("lease_noncurrent", "lease_current") if k in x}
    if not leases and "lease_total" in x:
        leases = {"lease_total": x["lease_total"]}
    if x.get("lease_inside") and borrowings:  # see debt_facts.check_leases
        notes.append(f"Lease liabilities of {x['lease_inside'] / 1e6:,.1f} million are not added: "
                     "by the reports, the borrowings seem to include them.")
    if not leases:
        return {}
    if notes_tagged and {"fin_liab_noncurrent", "fin_liab_current"} & set(borrowings):
        notes.append("Lease liabilities are not added: total financial liabilities, which "
                     "normally include them, are used as the debt.")
        return {}
    if (not notes_tagged and any("fin_liab" in k for k in borrowings)
            and _leases_inside(x, leases)):
        notes.append("Lease liabilities are not added: they are already in the financial "
                     "liabilities, because the balance sheet has no room for a line of their own.")
        return {}
    return leases


# Leases are inside the financial liabilities if the other lines leave no room for them. Nokian
# Tyres 2025: 725.9 - 718.2 financial - 7.6 other = 0.1, but the leases are 73.7.
def _leases_inside(x: dict[str, float], leases: dict[str, float]) -> bool:
    room = {f"lease_{side}": x[f"lease_room_{side}"] for side in ("noncurrent", "current")
            if f"lease_room_{side}" in x}
    if "lease_total" in leases:
        room = {"lease_total": sum(room.values())} if len(room) == 2 else {}
    found = set()
    for key, lease in leases.items():
        if lease and key in room:
            share = room[key] / lease
            if -0.1 <= share < 0.9:
                found.add(True)
            elif 0.9 <= share <= 1.1:
                found.add(False)
    if len(found) == 1:
        return found.pop()
    raise _Unknown("lease liabilities are tagged next to financial liabilities, and the figures "
                   "do not show whether they are already included in them")


# Ahold Delhaize has its leases in "other financial liabilities"
def _check_hidden_leases(x, noncurrent, current) -> None:
    for side, borrowings in (("noncurrent", noncurrent), ("current", current)):
        other = x.get(f"other_fin_liab_{side}")
        if (other and borrowings and f"other_fin_liab_{side}" not in borrowings
                and other > sum(borrowings.values())):
            raise _Unknown("other financial liabilities exceed the borrowings and no lease "
                           "liabilities are tagged, so leases may be hidden in them")


# The most complete one. With equals the first wins, so the latest filing comes first.
def choose(candidates: list[Debt]) -> Debt | None:
    return max(candidates, key=lambda d: d.status, default=None)


# If long-term borrowings are tagged in some years, a year with only short-term debt or leases
# lacks a part. It would look like all of the debt.
def drop_partial_years(by_year: dict[int | str, Debt]) -> dict[int | str, Debt]:
    if not any(d.status == COMPLETE for d in by_year.values()):
        return by_year
    partial = Debt(INCOMPLETE, problem=(
        "no long-term borrowings are tagged, unlike at other dates. The data leaves out amounts that "
        "a report shows only in parts, such as by lender"))
    return {fy: debt if debt.status in (COMPLETE, INCOMPLETE) else partial
            for fy, debt in by_year.items()}
