from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ifrsflow.ratios import Ctx
from ifrsflow.workbook import AMT, MULT, MULT1, PCT, PER_SHARE, RATIOS

CHANGE_PCT = "+0.0%;-0.0%;0.0%"
CHANGE_PP = '+0.0" pp";-0.0" pp";0.0" pp"'  # percentage points
CHANGE_AMT = "+#,##0;-#,##0;0"

IMPROVING, STABLE, WEAKENING, MIXED = "Improving", "Stable", "Weakening", "Mixed"
# Changes that a percentage would only confuse: from almost nothing, or to and from a loss
MOST, MOST_PP = 10, 100
HUGE, HUGE_PP, HUGE_DROP_PP = "> 1000%", "> 100 pp", "< -100 pp"
OK, FLAG, NO_DATA = "OK", "FLAG", "No data"

# A formula and the cells it cannot do without
Formula = tuple[str, list[str]]


# What to say instead of a percentage when a figure is or was negative
@dataclass
class Signs:
    down: str
    up: str
    still: str
    why: str


PROFIT = Signs("turned to loss", "turned to profit", "still a loss", "loss")
CASH = Signs("turned negative", "turned positive", "still negative", "negative")


@dataclass
class Trend:
    label: str
    fmt: str
    change_fmt: str
    latest: Callable[[Ctx], Formula]
    change: Callable[[Ctx, str], Formula]  # from the year in the given column to the latest
    stable: Callable[[Ctx], str]           # a change up to this size counts as stable
    more_is_better: bool = True
    signs: Signs | None = None

    def grew(self, cell: str, stable: str) -> str:
        up = [HUGE, HUGE_PP, *([self.signs.up] if self.signs else [])]
        return _any(f"N({cell})>{stable}", cell, up)

    def fell(self, cell: str, stable: str) -> str:
        down = [HUGE_DROP_PP, *([self.signs.down] if self.signs else [])]
        return _any(f"N({cell})<-{stable}", cell, down)

    def comparable(self, cell: str) -> str:
        return (f'AND({cell}<>"",{cell}<>"{self.signs.still}")' if self.signs else f'{cell}<>""')


def _any(condition: str, cell: str, texts: list[str]) -> str:
    return "OR(" + ",".join([condition, *(f'{cell}="{text}"' for text in texts)]) + ")"


@dataclass
class RedFlag:
    label: str
    fmt: str
    limit: float
    limit_fmt: str
    figure: Callable[[Ctx], Formula | None]
    # (context, limit cell) -> condition; None compares the figure itself with the limit
    raised: Callable[[Ctx, str], Formula] | None = None
    above: bool = False  # flagged above the limit instead of below it (when raised is None)


# now / then - 1, blank from zero or below. The split factor puts both years on today's shares:
# split is "/" for amounts per share and "*" for share counts.
def _relative(key: str, split: str = "") -> Callable[[Ctx, str], Formula]:
    def change(c: Ctx, col: str) -> Formula:
        now, then = c.r(key), c.book.ref(key, col)
        refs = [now, then]
        a, b = now, then
        if split:
            f_now, f_then = c.r("split_factor"), c.book.ref("split_factor", col)
            refs += [f_now, f_then]
            a, b = f"({now}{split}{f_now})", f"({then}{split}{f_then})"
        return f'IF({then}<=0,"",{a}/{b}-1)', refs
    return change


# The growth, or words where a percentage would mislead
def _change(key: str, split: str = "", signs: Signs | None = None) -> Callable[[Ctx, str], Formula]:
    growth = _relative(key, split)

    def change(c: Ctx, col: str) -> Formula:
        now, then = c.r(key), c.book.ref(key, col)
        number, refs = growth(c, col)
        capped = f'IF({then}<=0,"",IF({number}>{MOST},"{HUGE}",{number}))'
        if not signs:
            return capped, refs
        return (f'IF({now}<=0,IF({then}<=0,"{signs.still}","{signs.down}"),'
                f'IF({then}<=0,"{signs.up}",{capped}))'), refs
    return change


def _margin_change(c: Ctx, col: str) -> Formula:
    now, then = (c.book.ref("operating_margin", x, RATIOS) for x in (c.col, col))
    change = f"({now}-{then})*100"
    return (f'IF({change}>{MOST_PP},"{HUGE_PP}",IF({change}<-{MOST_PP},"{HUGE_DROP_PP}",{change}))',
            [now, then])


def _net_debt_change(c: Ctx, col: str) -> Formula:
    now, then = c.r("net_debt"), c.book.ref("net_debt", col)
    return f"{now}-{then}", [now, then]


def _item(key: str) -> Callable[[Ctx], Formula]:
    return lambda c: (c.r(key), [c.r(key)])


def _ratio(key: str) -> Callable[[Ctx], Formula]:
    def figure(c: Ctx) -> Formula:
        ref = c.book.ref(key, c.col, RATIOS)
        return ref, [ref]
    return figure


TRENDS = [
    Trend("Revenue", AMT, CHANGE_PCT, _item("revenue"), _change("revenue"),
          lambda c: "0.05"),
    Trend("Operating margin", PCT, CHANGE_PP, _ratio("operating_margin"),
          _margin_change, lambda c: "1"),
    Trend("Diluted EPS", PER_SHARE, CHANGE_PCT, _item("eps_diluted"),
          _change("eps_diluted", split="/", signs=PROFIT), lambda c: "0.05", signs=PROFIT),
    Trend("Free cash flow", AMT, CHANGE_PCT, _item("free_cash_flow"),
          _change("free_cash_flow", signs=CASH), lambda c: "0.05", signs=CASH),
    # in money, because net debt is often negative or close to zero
    Trend("Net debt", AMT, CHANGE_AMT, _item("net_debt"), _net_debt_change,
          lambda c: f"0.05*N({c.r('total_assets')})", more_is_better=False),
    Trend("Diluted shares (millions)", AMT, CHANGE_PCT, _item("shares_diluted_avg"),
          _change("shares_diluted_avg", split="*"), lambda c: "0.02", more_is_better=False),
]


def _margin_vs_average(c: Ctx) -> Formula | None:
    if len(c.three_before) < 3:
        return None
    now, *before = (c.book.ref("operating_margin", x, RATIOS) for x in (c.col, *c.three_before))
    return f"({now}-AVERAGE({','.join(before)}))*100", [now, *before]


def _share_growth(c: Ctx) -> Formula | None:
    return _relative("shares_diluted_avg", split="*")(c, c.prev) if c.prev else None


# top / bottom, or the given text when bottom is not positive
def _over(top: str, bottom: str, otherwise: str) -> Callable[[Ctx], Formula]:
    def figure(c: Ctx) -> Formula:
        t, b = c.r(top), c.r(bottom)
        return f'IF({b}<=0,"{otherwise}",{t}/{b})', [t, b]
    return figure


def _outside_operations(c: Ctx) -> Formula:
    pretax, operating = c.r("pretax_income"), c.r("operating_income")
    return f'IF({pretax}<=0,"",MAX(0,{pretax}-{operating})/{pretax})', [pretax, operating]


# A condition on the inputs, so that it also works when the ratio itself is blank
def _inputs(condition: str, *keys: str) -> Callable[[Ctx, str], Formula]:
    def raised(c: Ctx, limit: str) -> Formula:
        refs = [c.r(k) for k in keys]
        return condition.format(*refs, limit=limit), refs
    return raised


RED_FLAGS = [
    RedFlag("Revenue growth", CHANGE_PCT, 0, '"< "0%', _ratio("revenue_growth")),
    RedFlag("Operating margin vs 3-year average", CHANGE_PP, -2, '"< "0" pp";"< -"0" pp"',
            _margin_vs_average),
    RedFlag("Net income", AMT, 0, '"< "0', _item("net_income")),
    # MAX: a company making a loss is flagged if it also burns cash
    RedFlag("Free cash flow / net income", PCT, 0.8, '"< "0%',
            _over("free_cash_flow", "net_income", "loss"),
            _inputs("{0}<{limit}*MAX(0,{1})", "free_cash_flow", "net_income")),
    # investment gains and the like: they are in EPS and P/E, but may not come again
    RedFlag("Profit from outside operations", PCT, 0.1, '"> "0%', _outside_operations, above=True),
    RedFlag("Net debt / EBITDA", MULT, 3, '"> "0"x"', _over("net_debt", "ebitda", "EBITDA ≤ 0"),
            _inputs("AND({0}>0,{0}>{limit}*{1})", "net_debt", "ebitda")),
    RedFlag("Interest coverage", MULT1, 3, '"< "0"x"',
            _over("operating_income", "interest_expense", "no interest"),
            _inputs("{0}<{limit}*{1}", "operating_income", "interest_expense")),
    RedFlag("Current ratio", MULT, 1, '"< "0"x"', _ratio("current_ratio")),
    RedFlag("Share count growth", CHANGE_PCT, 0.02, '"> "0%', _share_growth, above=True),
    RedFlag("Dividends / free cash flow", PCT, 1, '"> "0%',
            _over("dividends_paid", "free_cash_flow", "FCF ≤ 0"),
            _inputs("AND({0}>0,{0}>{limit}*{1})", "dividends_paid", "free_cash_flow")),
]
