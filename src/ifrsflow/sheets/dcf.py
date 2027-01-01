from __future__ import annotations

from xlsxwriter.utility import xl_col_to_name

from ifrsflow.assumptions import Assumption
from ifrsflow.company_data import CompanyData
from ifrsflow.ratios import MIN_PEG_GROWTH, Ctx
from ifrsflow.sheets.gaps import MISSING_INPUTS, no_growth, reason
from ifrsflow.sheets.layout import fitted_width, header_row, row_lines, sheet_title
from ifrsflow.workbook import (
    AMT,
    DCF,
    GREY,
    INPUT_BLUE,
    LIGHT,
    NAVY,
    PCT,
    PER_SHARE,
    WARNING,
    Book,
    Text,
    pt_to_px,
)

ASSUMPTION_LABELS = {
    "bond_yield": ("AAA corporate bond yield (Graham)", "AAA-yrityslainojen korko"),
    "growth_cap": ("Growth cap", ""),
    "discount_rate": ("Discount rate", "Tuottovaatimus (diskonttokorko)"),
    "long_term_growth": ("Long-term growth after year 10", ""),
}
FORECAST_YEARS, STEADY_YEARS = 10, 5  # growth is even for 5 years, then slows down
AVERAGE_YEARS = 3  # of free cash flow, for the second value
COLUMNS = 2 + FORECAST_YEARS
NOTES = [
    "Growth is the same for 5 years and then slows evenly to the long-term rate in year 10.",
    "Past EPS growth stands in for future cash flow growth: a rough guess, not a forecast.",
    ("Free cash flow is after interest paid, and net debt is also subtracted, so the value is "
     "somewhat too low for companies with a lot of debt."),
    ("Year 1 is discounted by a full year, and net debt is from the newest report. Not suitable for "
     "banks and insurers."),
    ("Pay in shares is not a cash cost, so it is not deducted here. It still costs the owners: the "
     "value is too high for companies that use it a lot."),
]


# Ten years of free cash flow and the time after them, discounted to today. `ctx` has the cells
# behind the Latest column of the Valuation sheet.
def write_dcf(book: Book, data: CompanyData, assumptions: dict[str, Assumption], ctx: Ctx) -> None:
    sheet_title(book, DCF, "Discounted cash flow (DCF)",
                f"{data.currency} millions. What the future free cash flows are worth today, if the "
                "assumptions hold. Change a blue cell to see its effect; to keep the change, edit "
                "assumptions.csv.")
    _assumptions(book, assumptions)
    _starting_point(book, data)
    _forecast(book)
    _value_per_share(book, data, ctx)

    row = book.rows[DCF]["gaps"] = max(book.rows[DCF].values()) + 1
    book.put(DCF, row, 1, f'=IF(C{row}="","","{MISSING_INPUTS}")', bold=True)
    book.put(DCF, row, 3, _gaps(book, data), font_color=WARNING, font_size=9)
    notes_from = row + (2 if book.result(f"=C{row}", DCF) else 1)
    for r, note in enumerate(NOTES, start=notes_from):
        book.put(DCF, r, 1, note, italic=True, font_color=GREY, font_size=9)

    for c in (1, 2):
        labels = [book.value(DCF, r, c) or "" for r in range(4, row)]
        book.ws[DCF].set_column_pixels(c - 1, c - 1, fitted_width(labels, minimum=190))
    book.ws[DCF].set_column_pixels(2, COLUMNS - 1, pt_to_px(62))


def _cell(book: Book, key: str) -> str:
    return book.ref(key, "C", DCF)


def _table(book: Book, title: str, columns: list[str], items: list[str]) -> None:
    header = max(book.rows[DCF].values(), default=2) + 2
    header_row(book, DCF, header, [title, "Suomeksi", *columns])
    book.style(DCF, header, range(1, COLUMNS + 1), bg_color=NAVY)
    book.rows[DCF].update({key: r for r, key in enumerate(items, start=header + 1)})
    row_lines(book, DCF, header + 1, header + len(items), COLUMNS)


def _label(book: Book, key: str, en: str, fi: str) -> int:
    row = book.rows[DCF][key]
    book.put(DCF, row, 1, en)
    book.put(DCF, row, 2, fi, italic=True, font_color=GREY)
    return row


def _line(book: Book, key: str, en: str, fi: str, expr: str, required: list[str], fmt: str,
          bold: bool = False) -> None:
    row = _label(book, key, en, fi)
    book.guarded(DCF, row, 3, expr, required, num_format=fmt, align="right")
    if bold:
        book.style(DCF, row, range(1, COLUMNS + 1), bold=True, bg_color=LIGHT)


def _assumptions(book: Book, assumptions: dict[str, Assumption]) -> None:
    _table(book, "Assumption", ["Value", "Source"], list(ASSUMPTION_LABELS))
    book.style(DCF, 4, range(4, 5), align="left", indent=1)
    for key, (en, fi) in ASSUMPTION_LABELS.items():
        row = _label(book, key, en, fi)
        book.put(DCF, row, 3, assumptions[key].percent / 100, num_format="0.00%", align="right",
                 font_color=INPUT_BLUE)
        book.put(DCF, row, 4, Text(assumptions[key].source), font_color=GREY, indent=1)


def _starting_point(book: Book, data: CompanyData) -> None:
    enough = len(data.years) >= AVERAGE_YEARS
    _table(book, "Starting point", ["Value"],
           ["eps_cagr", "growth", "fcf", *(["fcf_average"] if enough else [])])
    cagr, fcf = book.latest("eps_cagr"), book.newest("free_cash_flow")
    _line(book, "eps_cagr", "EPS growth, yearly average of 5 years", "Tulos/osake, vuosikasvu 5 v.",
          cagr, [cagr], PCT)
    growth, cap = _cell(book, "eps_cagr"), _cell(book, "growth_cap")
    _line(book, "growth", "Growth used (at most the cap)", "", f"MIN({growth},{cap})", [growth, cap],
          PCT, bold=True)
    _line(book, "fcf", f"Free cash flow {data.period_name(data.newest)}", "Vapaa kassavirta",
          fcf, [fcf], AMT)
    if enough:
        end = len(data.years)
        past = [book.ref("free_cash_flow", col) for col in book.year_cols[end - AVERAGE_YEARS:end]]
        _line(book, "fcf_average",
              f"Free cash flow, average FY{data.years[-AVERAGE_YEARS]}–{data.years[-1]}", "",
              f"AVERAGE({','.join(past)})", past, AMT)


def _forecast(book: Book) -> None:
    _table(book, "Forecast", [f"Year {i}" for i in range(1, FORECAST_YEARS + 1)],
           ["year_growth", "year_fcf", "discount_factor", "present_value"])
    growth_row = _label(book, "year_growth", "Growth", "")
    fcf_row = _label(book, "year_fcf", "Free cash flow", "Vapaa kassavirta")
    factor_row = _label(book, "discount_factor", "Discount factor", "Diskonttaustekijä")
    value_row = _label(book, "present_value", "Present value", "Nykyarvo")

    start, end, rate = (_cell(book, key) for key in ("growth", "long_term_growth", "discount_rate"))
    previous = _cell(book, "fcf")
    for year in range(1, FORECAST_YEARS + 1):
        c = 2 + year
        growth, fcf, factor = (f"{xl_col_to_name(c - 1)}{row}"
                               for row in (growth_row, fcf_row, factor_row))
        slowed = max(0, year - STEADY_YEARS)
        this_growth = start
        if slowed:
            this_growth += f"+({end}-{start})*{slowed}/{FORECAST_YEARS - STEADY_YEARS}"
        book.guarded(DCF, growth_row, c, this_growth, [start, end], num_format=PCT, align="right")
        # a company that burns cash cannot be valued by letting the burn grow
        book.guarded(DCF, fcf_row, c, f'IF({previous}<=0,"",{previous}*(1+{growth}))',
                     [previous, growth], num_format=AMT, align="right")
        book.guarded(DCF, factor_row, c, f"1/(1+{rate})^{year}", [rate], num_format="0.000",
                     align="right")
        book.guarded(DCF, value_row, c, f"{fcf}*{factor}", [fcf, factor], num_format=AMT,
                     align="right")
        previous = fcf


def _value_per_share(book: Book, data: CompanyData, ctx: Ctx) -> None:
    def cell(key: str) -> str:
        return _cell(book, key)

    def line(key: str, en: str, fi: str, expr: str, required: list[str], fmt: str,
             bold: bool = False) -> None:
        _line(book, key, en, fi, expr, required, fmt, bold)

    ccy, rows = data.currency, book.rows[DCF]
    claimants = [claimant for claimant in (
        ("preferred", "− Preferred stock", "− Etuosakkeet", ctx.preferred()),
        ("redeemable", "− Redeemable stock and minority interests", "− Lunastettavat osakkeet",
         ctx.redeemable())) if claimant[-1]]
    _table(book, "Value per share", ["Value"],
           ["sum_pv", "terminal", "terminal_pv", "ev", "net_debt", "minority",
            *(key for key, *_ in claimants), "equity", "shares", "per_share", "price",
            "terminal_share",
            *(["per_share_average"] if "fcf_average" in rows else [])])

    year_10 = xl_col_to_name(COLUMNS - 1)
    last_fcf, last_factor = f"{year_10}{rows['year_fcf']}", f"{year_10}{rows['discount_factor']}"
    end, rate, present_value = cell("long_term_growth"), cell("discount_rate"), rows["present_value"]
    line("sum_pv", "Present value of the 10 years", "",
         f"SUM(C{present_value}:{year_10}{present_value})", [f"{year_10}{present_value}"], AMT)
    line("terminal", "Value of the years after, in year 10", "Jäännösarvo",
         f'IF({rate}<={end},"",{last_fcf}*(1+{end})/({rate}-{end}))', [last_fcf, rate, end], AMT)
    line("terminal_pv", "The same, present value", "Jäännösarvon nykyarvo",
         f"{cell('terminal')}*{last_factor}", [cell("terminal"), last_factor], AMT)
    line("ev", "Value of the business", "Yritysarvo",
         f"{cell('sum_pv')}+{cell('terminal_pv')}", [cell("sum_pv"), cell("terminal_pv")], AMT)

    net_debt, shares, price = ctx.r("net_debt"), ctx.r("market_cap_shares"), book.latest("price")
    total, parent = ctx.r("total_equity"), ctx.r("equity_parent")
    line("net_debt", "− Net debt", "− Nettovelka", net_debt, [net_debt], AMT)
    line("minority", "− Non-controlling interests", "− Määräysvallattomien osuus",
         f"IF(COUNT({total},{parent})=2,{total}-{parent},0)", [], AMT)
    claims = f"{cell('net_debt')}-{cell('minority')}"
    for key, en, fi, amount in claimants:
        line(key, en, fi, amount, [], AMT)
        claims += f"-{cell(key)}"
    line("equity", "Value of the shares", "", f"{cell('ev')}-{claims}",
         [cell("ev"), cell("net_debt")], AMT)
    line("shares", "Shares (millions)", "", shares, [shares], AMT)
    line("per_share", f"DCF value per share ({ccy})", "",
         f'IF({cell("equity")}<=0,"",{cell("equity")}/{cell("shares")})',
         [cell("equity"), cell("shares")], PER_SHARE, bold=True)
    line("price", f"Latest share price ({ccy})", "", price, [price], PER_SHARE)
    line("terminal_share", "Share of the value from after year 10", "Jäännösarvon osuus arvosta",
         f"{cell('terminal_pv')}/{cell('ev')}", [cell("terminal_pv"), cell("ev")], PCT)

    if "fcf_average" not in rows:
        return
    # the value of the business grows in step with the cash flow it starts from
    average, start = cell("fcf_average"), cell("fcf")
    equity = f"({cell('ev')}*{average}/{start}-{claims})"
    line("per_share_average", f"DCF value with the average cash flow ({ccy})", "",
         f'IF(OR({average}<=0,{equity}<=0),"",{equity}/{cell("shares")})',
         [average, start, cell("ev"), cell("net_debt"), cell("shares")], PER_SHARE)


# A formula with the reasons for blank estimates. Empty if nothing is missing.
def _gaps(book: Book, data: CompanyData) -> str:
    cagr = book.latest("eps_cagr")
    eps, fcf, net_debt, shares = (book.newest(key) for key in (
        "eps_diluted", "free_cash_flow", "net_debt", "market_cap_shares"))
    growth, end, rate, equity = (_cell(book, key) for key in (
        "growth", "long_term_growth", "discount_rate", "equity"))
    not_growing = reason(f"{cagr}<=0", "EPS is not growing (PEG)", reason(
        f"{cagr}<{MIN_PEG_GROWTH}", f"EPS grows less than {MIN_PEG_GROWTH:.0%} a year (PEG)"))
    falling = reason(f"8.5+2*{growth}*100<=0", "EPS falls too fast for the formula (Graham)")
    parts = [reason(f"COUNT({cagr})<1",
                    f"no 5-year EPS growth: {no_growth(data)} (Graham, DCF, PEG)",
                    f"{not_growing}&{falling}"),
             reason(f"COUNT({eps})<1", "no diluted EPS (Graham)")]
    no_average = '""'
    if "fcf_average" in book.rows[DCF]:
        average = _cell(book, "fcf_average")
        no_average = reason(
            f"COUNT({average})<1", "free cash flow of a past year is not known (3-year average)",
            reason(f"{average}<=0", "the average free cash flow ≤ 0 (3-year average)"))
    net_debt_problem = "net debt is not known"
    if data.debt.get(data.newest) is None:
        net_debt_problem += ", as no loans were found in the report"
    parts += [reason(f"COUNT({fcf})<1", "free cash flow is not known (DCF)",
                     reason(f"{fcf}<=0", "free cash flow ≤ 0 (DCF)", no_average)),
              reason(f"COUNT({net_debt})<1", f"{net_debt_problem} (DCF)")]
    too_much_debt = reason(f"{equity}<=0", "net debt is larger than the value of the business (DCF)")
    parts += [reason(f"COUNT({shares})<1", "no share count (DCF)"),
              reason(f"{rate}<={end}", "the discount rate is not above the long-term growth (DCF)"),
              f'IF(COUNT({equity})<1,"",{too_much_debt})']
    return f"=MID({'&'.join(parts)},3,999)"
