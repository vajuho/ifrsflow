from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from ifrsflow.assumptions import Assumption
from ifrsflow.checks import (
    FLAG,
    IMPROVING,
    MIXED,
    NO_DATA,
    OK,
    RED_FLAGS,
    STABLE,
    TRENDS,
    WEAKENING,
    RedFlag,
    Trend,
)
from ifrsflow.company_data import CompanyData
from ifrsflow.ltm import LTM, OLD, PLUS, QUARTER_DIVIDEND
from ifrsflow.models import Company
from ifrsflow.ratios import (
    BANK_KEY_FIGURES,
    BANK_VALUATION,
    KEY_FIGURES,
    VALUATION_FIGURES,
    Ctx,
)
from ifrsflow.sheets.charts import (
    CHARTS,
    HEADER_HEIGHT,
    LINE_HEIGHT,
    SUMMARY_WIDTHS,
    fair_value_chart,
    period_chart,
    place_charts,
)
from ifrsflow.sheets.gaps import blank_because, no_growth
from ifrsflow.sheets.layout import across, is_number, row_lines
from ifrsflow.sheets.market import split_doubt
from ifrsflow.workbook import (
    AMT,
    BORDER,
    DATE,
    DCF,
    GREY,
    INCOME,
    LIGHT,
    MARKET,
    NAVY,
    PER_SHARE,
    SUMMARY,
    WARNING,
    WHITE,
    Book,
    pt_to_px,
)
from ifrsflow.xlformula import day_number

log = logging.getLogger(__name__)

SUMMARY_COLS = len(SUMMARY_WIDTHS)
APART = 1.5  # a warning if the highest fair value is this many times the lowest
WRONG_UNIT_PE = (0.3, 1000)  # a P/E outside these: probably a wrong unit or a lost decimal point
PEAK, PAST_YEARS = 2, 5  # EPS above this many times the average of the past years: a warning
OUTSIDE = 0.1  # share of the profit from outside operations that gets a warning
OLD_AFTER_DAYS = 200  # the age of figures that gets a warning, and the same for these:
OLD_PRICE_DAYS, OLD_CHECK_DAYS, OLD_YIELD_DAYS = 7, 7, 30
ANNUAL_MISSING_DAYS = 490  # the next annual report should be out by then
WEAK_START = 0.6  # of the average EPS of the two years before
DIVIDEND_CUT = 0.75  # the newest dividends / those of the last twelve months
GREY_NOTE = {"italic": True, "font_color": GREY}
RED_NOTE = {"bold": True, "font_color": WARNING}
BANK = ("This is a bank, an insurer or a broker: look at P/E, P/B, ROE and dividends. Net debt, EV, EBITDA, "
        "free cash flow and the fair value estimates do not suit it, so they are left out.")


# `ctx` has the cells behind the Latest column of the Valuation sheet
def write_summary(book: Book, company: Company, data: CompanyData, ctx: Ctx,
                  assumptions: dict[str, Assumption], today: date, prices_csv: Path | None) -> None:
    key_header = _heading(book, company, data)
    has_price = is_number(book.value(MARKET, book.rows[MARKET]["latest"], 3))
    key_items, value_items = _key_items(book, data), _value_items(book, data, ctx, has_price)
    amounts = sum(fmt == AMT for _, _, _, fmt, _ in key_items)
    value_header = 1 + _block(book, key_header, f"Key figures {data.period_name(data.newest)}",
                              key_items, light_from=amounts)
    after_value = _block(book, value_header, "Valuation (latest)", value_items)

    dcf, estimates = {}, []
    if not data.financial:
        dcf = {key: book.ref(key, "C", DCF) for key in book.rows[DCF]}
        estimates = _estimates(book, dcf)
    shown = _shown(book, estimates)
    notes = [(_price_note(book, data, after_value, prices_csv, today), GREY_NOTE),
             *_figure_notes(book, data, ctx, dcf, shown, has_price, today)]
    trends_header = fair_header = _notes(book, after_value, notes)
    fair_chart, fair_items = None, []
    if shown:
        fair_items = estimates
        if has_price:
            fair_items = [_link("Share price", book.latest("price"), PER_SHARE), *estimates,
                          _link("PEG (Lynch): P/E / growth", book.latest("peg"), PER_SHARE)]
        after_fair = _block(book, fair_header, "Fair value estimates", fair_items)
        first = fair_header + 1 + has_price
        last = first + len(estimates) - 1
        if has_price:
            fair_chart = fair_value_chart(book, data, fair_header + 1, last)
        fair_notes = _fair_value_notes(book, after_fair, f"B{first}:B{last}", data, ctx, dcf,
                                       assumptions["bond_yield"].as_of, today)
        trends_header = _notes(book, after_fair, fair_notes)
    after_trends = _trends(book, trends_header, ctx, data)
    after_flags = _red_flags(book, after_trends + 1, ctx, data)

    def height(items: list) -> int:
        return HEADER_HEIGHT + LINE_HEIGHT * len(items)

    if data.financial:  # one chart, as high as both blocks and the row between them
        drawn, beside = CHARTS[:1], [(key_header, height(key_items) + 15 + height(value_items))]
    else:
        drawn, beside = CHARTS, [(key_header, height(key_items))]
        if has_price:  # otherwise the block is too low for a chart
            beside.append((value_header, height(value_items)))
    charts = [chart for args in drawn if (chart := period_chart(book, data, *args))]
    place_charts(book, charts, beside, fair_chart, (fair_header, height(fair_items)),
                 after_flags + 1)

    # Last, so that the line under the subtitle replaces any other border there
    book.style(SUMMARY, 2, range(1, SUMMARY_COLS + 1), bottom=2, bottom_color=NAVY)


# Returns the row for the first block
def _heading(book: Book, company: Company, data: CompanyData) -> int:
    ws = book.ws[SUMMARY]
    for c, width in enumerate(SUMMARY_WIDTHS):
        ws.set_column_pixels(c, c, pt_to_px(width))
    book.put(SUMMARY, 1, 1, company.name, bold=True, font_size=24, font_color=NAVY)
    ws.set_row(0, 36)
    ws.set_row(1, 20)
    basis = "Last 12 months (LTM)" if data.ltm else f"Fiscal year {data.newest}"
    about = [company.ticker, f"{basis} to {data.year_end[data.newest]}", data.newest_report,
             f"{data.currency} millions"]
    book.put(SUMMARY, 2, 1, "  ·  ".join(text for text in about if text), **GREY_NOTE)
    if not data.financial:
        return 4
    book.put(SUMMARY, 3, 1, BANK, bold=True)
    ws.set_row(2, 24)
    return 5


# Each item is (label, formula, cells it needs, number format, value if they are blank). Returns the
# row after the block.
def _block(book: Book, header: int, title: str, items: list[tuple], light_from: int = 0) -> int:
    book.style(SUMMARY, header, range(1, 3), bg_color=NAVY)
    book.put(SUMMARY, header, 1, title, bold=True, font_color=WHITE, font_size=11)
    book.ws[SUMMARY].set_row(header - 1, HEADER_HEIGHT)
    for i, (label, expr, required, fmt, *if_blank) in enumerate(items):
        r = header + 1 + i
        look = {"bottom": 1, "bottom_color": NAVY if i == len(items) - 1 else BORDER}
        if i >= light_from:
            look["bg_color"] = LIGHT
        book.put(SUMMARY, r, 1, label, **look)
        book.guarded(SUMMARY, r, 2, expr, required, *if_blank, bold=True, align="right",
                     num_format=fmt, **look)
        book.ws[SUMMARY].set_row(r - 1, LINE_HEIGHT)
    return header + 1 + len(items)


def _link(label: str, ref: str, fmt: str, if_blank: str = '""') -> tuple:
    return label, ref, [ref], fmt, if_blank


def _key_items(book: Book, data: CompanyData) -> list[tuple]:
    items = []
    for label, sheet, key, fmt in KEY_FIGURES:
        col = book.newest_col
        if data.financial and key not in BANK_KEY_FIGURES:
            continue
        if key == "revenue" and data.get(key, data.newest) is None:
            if data.get(key, data.years[-1]) is not None:  # JPMorgan tags it once a year
                label, col = f"Revenue (FY{data.years[-1]})", book.year_cols[len(data.years) - 1]
            elif data.financial:
                continue
        items.append(_link(label, book.ref(key, col, sheet), fmt))
    return items


# Without a price, only the EPS is left
def _value_items(book: Book, data: CompanyData, ctx: Ctx, has_price: bool) -> list[tuple]:
    def when_not_positive(key: str, text: str, amount: str = "") -> str:
        return f'IF(COUNT({ctx.r(key)})<1,"",IF({amount or ctx.r(key)}<=0,"{text}",""))'

    if_blank = {"pe": when_not_positive("eps_diluted", "loss"),
                "pb": when_not_positive("equity_parent", "negative equity", ctx.common_equity()),
                "dividend_yield": f'"{data.no_dividend(data.newest) or ""}"'}
    if not data.financial:
        if_blank["ev_ebitda"] = when_not_positive("ebitda", "EBITDA ≤ 0")
    if not has_price:
        return [_link(label, book.latest(key), fmt)
                for label, key, fmt in VALUATION_FIGURES if key == "eps"]
    items = [_link("Price date", f"'{MARKET}'!F{book.rows[MARKET]['latest']}", DATE)]
    for label, key, fmt in VALUATION_FIGURES:
        if data.financial and key not in BANK_VALUATION:
            continue
        if key == "price":
            label = f"Share price ({data.currency})"
        if key == "pe":
            label = f"P/E ({'last 12 months' if data.ltm else f'FY{data.newest} earnings'})"
        items.append(_link(label, book.latest(key), fmt, if_blank.get(key, '""')))
        if key == "dividend_yield" and data.get(QUARTER_DIVIDEND, data.newest):
            items.append(_link("Dividend yield, newest quarter × 4",
                               book.latest("dividend_yield_now"), fmt))
    return items


# Writes lines of small text and returns the row for the next block. Formulas that are blank now
# can get a text when a price is typed in: they share the empty row before the next block.
def _notes(book: Book, row: int, notes: list[tuple[str, dict]]) -> int:
    blank = [note for note in notes if note[0].startswith("=") and not book.result(note[0], SUMMARY)]
    shown = [note for note in notes if note not in blank]
    for r, (text, style) in enumerate(shown, start=row):
        across(book, SUMMARY, r, pt_to_px(sum(SUMMARY_WIDTHS)), SUMMARY_COLS, text,
               font_size=8, **style)
    end = row + len(shown)
    if blank:
        *others, last = (f"({formula[1:]})" for formula, _ in blank)
        joined = "&".join([*(f'IF({text}="","",{text}&" ")' for text in others), last])
        book.put(SUMMARY, end, 1, f"={joined}", font_size=8, **blank[-1][1])
    return end + 1


# Bold and dark red while the note in this row starts with one of these texts
def _warn_if(book: Book, row: int, *starts: str) -> None:
    for text in starts:
        book.ws[SUMMARY].conditional_format(row - 1, 0, row - 1, 0, {
            "type": "text", "criteria": "begins with", "value": text,
            "format": book.wb.add_format({"bold": True, "italic": False, "font_color": WARNING})})


# A formula, so that it follows a price typed into the workbook
def _price_note(book: Book, data: CompanyData, row: int, prices_csv: Path | None,
                today: date) -> str:
    latest, day = book.rows[MARKET]["latest"], day_number(today)
    price, currency, source, dated, converted = (f"'{MARKET}'!{col}{latest}" for col in "CDEFH")
    pe, pb = book.latest("pe"), book.latest("pb")
    file = str(prices_csv or "the prices file")
    if len(file) > 60:
        file = f"the file {prices_csv.name}"
    file = file.replace('"', '""')
    none, foreign = "No latest share price", "The latest price is in"
    no_date, old, check = "The date of the share price", "Old share price", "Check the share price"
    _warn_if(book, row, none, foreign, no_date, old, check)

    age = (f'IF(COUNT({dated})<1,"{no_date} is not known: it may be old. ",'
           f'IF({day}-{dated}>{OLD_PRICE_DAYS},"{old}: "&({day}-{dated})&" days old when this '
           f'workbook was made ({today}). ",'
           f'IF({dated}>{day + 1},"{no_date} is in the future: check it. ","")))')
    low, high = WRONG_UNIT_PE
    wrong = (f'IF(COUNT({pe})<1,"",IF(OR({pe}<{low},AND({pe}>{high},N({pb})>50)),"{check}: P/E is "'
             f'&ROUND({pe},2)&". Is the decimal point in the right place? ",""))')
    doubt = split_doubt(book, data)
    usable = f"OR(COUNT({converted})=1,{doubt[0]})" if doubt else f"COUNT({converted})=1"
    note = (f'=IF(COUNT({price})<1,"{none}: type it in {file} and make the workbook again.",'
            f'IF({usable},{wrong}&{age}&"Price source: "&{source}&".","{foreign} "&{currency}&", the '
            f'report in {data.currency}: type the exchange rate (fx_rate, 1 "&{currency}&" in '
            f'{data.currency}) in {file} and make the workbook again."))')
    if str(shown := book.result(note, SUMMARY)).startswith(check):
        log.warning(shown)
    return note


# The notes under the valuation, after the one about the price
def _figure_notes(book: Book, data: CompanyData, ctx: Ctx, dcf: dict[str, str], estimates: list[str],
                  has_price: bool, today: date) -> list[tuple[str, dict]]:
    def has_value(key: str) -> bool:
        return is_number(book.result(f"={book.latest(key)}", SUMMARY))

    from_eps = [*(["P/E"] if has_value("pe") else []), *estimates]
    notes = [(text, RED_NOTE) for text in _age_warnings(data, today, from_eps)]
    if not data.has_interim and not data.newer_report and _age(data, today) <= OLD_AFTER_DAYS:
        notes.append(("The data source has annual reports only: there may be newer interim reports.",
                      GREY_NOTE))
    if data.may_have_adrs:
        note = _adr_note(book)
        is_question = str(book.result(note, SUMMARY)).startswith("Is ")
        notes.append((note, RED_NOTE if is_question else GREY_NOTE))
    unusual = []
    if text := _peak_earnings(data):
        assume = f" {_list(from_eps)} assume{'s' * (len(from_eps) == 1)} that profits stay at the new level."
        unusual.append(text + (assume if from_eps else ""))
    from_growth = [*(["PEG"] if has_value("peg") else []), *estimates]
    if estimates and (text := _weak_start(data)):
        unusual.append(f"{text}, so {_list(from_growth)} look{'s' * (len(from_growth) == 1)} too good.")
    if unusual:
        notes.append((" ".join(unusual), RED_NOTE))
    if data.preferred_unknown and has_price:
        what = "P/B is" if data.financial else "P/B and EV are"
        notes.append(((f"Preferred dividends are paid, but the stock is not in the data: {what} too "
                      "low."), RED_NOTE))
    notes += [(text, RED_NOTE) for text in (_discontinued_note(data), _dividend_note(data)) if text]
    notes += [(text, RED_NOTE) for text in data.doubts]
    if outside := _outside_note(book, ctx):
        notes.append((outside, RED_NOTE))
    if has_value("market_cap") and data.get("shares_outstanding", data.newest) is None:
        notes.append((("Market cap uses the average number of shares, as the data has no usable "
                       "count from the end of the period."), GREY_NOTE))
    if because := blank_because(book, data, ctx, has_price):
        notes.append((because, GREY_NOTE))
    if not estimates and not data.financial:
        if is_number(book.result(f"={dcf['eps_cagr']}", SUMMARY)):
            why = f'="No fair value estimates: "&{dcf["gaps"]}&"."'
        else:  # without growth none of the estimates can be calculated
            why = f"No fair value estimates, which need 5 years of EPS growth: {no_growth(data)}."
        notes.append((why, GREY_NOTE))
    return notes


# "PEG, Graham and DCF"
def _list(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _age(data: CompanyData, today: date) -> int:
    return (today - data.year_end[data.newest]).days


# `from_eps` has the names of the values shown that depend on the newest profits
def _age_warnings(data: CompanyData, today: date, from_eps: list[str]) -> list[str]:
    warnings, age = [], _age(data, today)
    if age > OLD_AFTER_DAYS:
        months = f"{round(age / 30.4)} months old"
        if data.newer_report:
            old = (f"A newer report is out ({data.newer_report}), but its figures are not in SEC's "
                   f"data. The figures here are {months}")
        elif data.ltm_problem:
            old = (f"There is a newer quarterly report, but {data.ltm_problem}. The figures here are "
                   f"{months}")
        else:
            old = f"Old figures: they are {months}"
            if age > ANNUAL_MISSING_DAYS and not data.ltm:
                old += ", as newer annual reports are missing from the data source"
            elif not data.has_interim:
                old += ", as the data source has annual reports only"
        warnings.append(f"{old}." + (f" {_list(from_eps)} may be far off: look up the newest EPS."
                                     if from_eps else ""))
    elif data.newer_report:
        warnings.append(f"A newer report is out ({data.newer_report}), but its figures are not in "
                        "SEC's data yet: look them up.")
    elif data.ltm_problem:
        warnings.append(f"There is a newer quarterly report, but {data.ltm_problem}.")
    if data.has_interim and not data.interim_read:
        warnings.append("Quarterly reports have not been read yet: make the workbook without "
                        "--offline.")
        return warnings
    if data.reports_on is None:
        warnings.append("It is not known when new reports were last looked for.")
    elif (today - data.reports_on).days > OLD_CHECK_DAYS:
        warnings.append(f"New reports were last looked for on {data.reports_on}.")
    return warnings


# TSMC: an American depositary receipt (ADR) stands for 5 shares, and no tag says how many
def _adr_note(book: Book) -> str:
    row = book.rows[MARKET]["latest"]
    price, currency, ratio = (f"'{MARKET}'!{col}{row}" for col in "CDJ")
    ask, given = "Is the price that of an ADR?", "The price is that of an ADR"
    return (f'=IF(COUNT({price})<1,"",IF(COUNT({ratio})=1,IF({ratio}=1,"","{given}, divided by "'
            f'&{ratio}&" shares."),IF({currency}="USD","{ask} One can stand for several shares, and '
            'then P/E and market cap are wrong: type shares_per_adr in the prices file (1 if it is '
            'one share).","")))')


# The EPS of the years before the newest figures, on today's share basis
def _past_eps(data: CompanyData) -> dict[int, float]:
    split, past = 1.0, {}
    for fy in reversed(data.years):
        split *= data.values["split_step"][fy]
        if fy != data.newest and (eps := data.get("eps_diluted", fy)) is not None:
            past[fy] = eps / split
    return past


# Booking's growth is counted from the pandemic: 90% a year
def _weak_start(data: CompanyData) -> str | None:
    past, base = _past_eps(data), data.years[-1] - 5
    start = data.get("eps_diluted", OLD) if data.ltm else past.get(base)
    before = [past[fy] for fy in (base - 2, base - 1) if fy in past]
    if not start or start < 0 or not before or start >= WEAK_START * sum(before) / len(before):
        return None
    return (f"EPS growth is counted from a weak year ({start:.2f}, the years before it "
            f"{sum(before) / len(before):.2f})")


# The newest EPS far above its own past can be the top of a cycle (Micron, 2026)
def _peak_earnings(data: CompanyData) -> str | None:
    now, past = data.get("eps_diluted", data.newest), _past_eps(data)
    years = sorted(past)[-PAST_YEARS:]
    if not now or len(years) < 3:
        return None
    average = sum(past[fy] for fy in years) / len(years)
    if now <= max(PEAK * average, 0):
        return None
    times = f"{now / average:.1f} times its" if average > 0 else "positive, unlike its"
    return (f"EPS of {now:.2f} is {times} average of FY{years[0]}–{years[-1]} "
            f"({average:.2f}).").replace("(-", "(−")


# Honeywell, 2026: a part of the profit is from the business it spun off. Its share of the last
# twelve months is not known, if the annual report did not show it apart yet.
def _discontinued_note(data: CompanyData) -> str | None:
    income, sold = (
        (data.ltm.get((LTM, item), {}).get(PLUS) if data.ltm else data.get(item, data.newest)) or 0.0
        for item in ("net_income", "discontinued_income"))
    if abs(sold) <= OUTSIDE * abs(income):
        return None
    when = "this year so far" if data.ltm else f"FY{data.newest}"
    kind = "a profit" if sold > 0 else "a loss"
    return (f"Net income of {when} includes {kind} of {abs(sold):,.0f} million from discontinued "
            "operations, such as a business that was sold. It is also in EPS and P/E.")


# Honeywell's dividend after the spin-off is much smaller than before
def _dividend_note(data: CompanyData) -> str | None:
    paid, quarter = (data.get(item, data.newest) or 0.0 for item in (
        "dividends_per_share", QUARTER_DIVIDEND))
    if not quarter or quarter * 4 >= DIVIDEND_CUT * paid:
        return None
    return (f"Dividend per share was {paid:.2f} in the last 12 months, but the newest quarter × 4 is "
            f"only {quarter * 4:.2f}: it was cut, or there was a special dividend.")


def _outside_note(book: Book, ctx: Ctx) -> str | None:
    if "operating_income" not in book.rows[INCOME]:  # many banks
        return None
    ebit, pretax, pe = ctx.r("operating_income"), ctx.r("pretax_income"), book.latest("pe")
    operating, before_tax = (book.result(f"={ref}", SUMMARY) for ref in (ebit, pretax))
    if not is_number(operating) or not is_number(before_tax) or min(operating, before_tax) <= 0:
        return None
    if (before_tax - operating) / before_tax <= OUTSIDE:
        return None
    return (f'=ROUND(({pretax}-{ebit})/{pretax}*100,0)&"% of the profit is from outside operations, '
            f'such as investment gains"&IF(COUNT({pe})<1,".",": P/E would be about "'
            f'&ROUND({pe}*{pretax}/{ebit},1)&" without it.")')


# Benjamin Graham's formula: (formula, cells it needs)
def _graham(book: Book, dcf: dict[str, str]) -> tuple[str, list[str]]:
    eps = book.latest("eps")
    multiple = f"(8.5+2*{dcf['growth']}*100)"
    return (f'IF(OR({eps}<=0,{multiple}<=0),"",{eps}*{multiple}*4.4/({dcf["bond_yield"]}*100))',
            [eps, dcf["growth"], dcf["bond_yield"]])


def _estimates(book: Book, dcf: dict[str, str]) -> list[tuple]:
    items = [("Graham value", *_graham(book, dcf), PER_SHARE),
             _link("DCF value", dcf["per_share"], PER_SHARE)]
    if "per_share_average" in dcf:
        items.append(_link("DCF value, 3-year average cash flow", dcf["per_share_average"],
                           PER_SHARE))
    return items


# "Graham" and "DCF", if they have a value
def _shown(book: Book, estimates: list[tuple]) -> list[str]:
    names = [label.split()[0] for label, expr, needed, *_ in estimates if is_number(book.result(
        f'=IF(COUNT({",".join(needed)})<{len(needed)},"",{expr})', SUMMARY))]
    return list(dict.fromkeys(names))


# How much to trust the estimates in the cells `estimates`
def _fair_value_notes(book: Book, row: int, estimates: str, data: CompanyData, ctx: Ctx,
                      dcf: dict[str, str], yield_date: date | None,
                      today: date) -> list[tuple[str, dict]]:
    def rounded(x: str) -> str:
        return f"ROUND({x},IF({x}<10,2,0))"

    low, high, apart = f"MIN({estimates})", f"MAX({estimates})", "The estimates range"
    basis = "rest on past growth and chosen assumptions, such as the discount rate (DCF sheet)."
    _warn_if(book, row, apart)
    notes = [((f'=IF({high}>{APART}*{low},"{apart} from "&{rounded(low)}&" to "&{rounded(high)}'
               f'&": trust none of them much. They {basis}","The estimates {basis}")'), GREY_NOTE)]
    if is_number(book.result(f"={dcf['eps_cagr']}", SUMMARY)):
        grew, used = "", ""
        if _not_comparable(ctx, data):  # as the profits too include the business that was sold
            grew = " (not comparable: see the warning under Trends)"
            used = ", not comparable: see the warning under Trends"
        rate = f"ROUND({dcf['growth']}*100,1)"
        notes.append(((f'=IF({dcf["eps_cagr"]}>{dcf["growth_cap"]},"Growth capped: EPS grew "'
                       f'&ROUND({dcf["eps_cagr"]}*100,1)&"% a year{grew}, Graham and DCF use "&{rate}'
                       f'&"%. PEG uses the full rate.","Growth used: "&{rate}&"% a year (5-year EPS '
                       f'growth{used}).")'), GREY_NOTE))
    advice = ""
    if yield_date is None or (today - yield_date).days > OLD_YIELD_DAYS:
        advice = "Look up the newest one and change it in assumptions.csv."
    elif yield_date > today:
        advice = "The date is in the future: check it in assumptions.csv."
    if advice:
        notes.append(((f'="Bond yield: "&ROUND({dcf["bond_yield"]}*100,2)&"% '
                       f'({yield_date or "date not known"}). {advice}"'), RED_NOTE))
    notes.append((f'=IF({dcf["gaps"]}="","","Blank because: "&{dcf["gaps"]}&".")', GREY_NOTE))
    return notes


# The five years start before a restatement of the revenue
def _not_comparable(ctx: Ctx, data: CompanyData) -> bool:
    return bool(ctx.five_back and data.revenue_breaks)


def _bar(book: Book, row: int, labels: list[str]) -> None:
    book.style(SUMMARY, row, range(1, SUMMARY_COLS + 1), bg_color=NAVY)
    for c, label in enumerate(labels, start=1):
        book.put(SUMMARY, row, c, label, bold=True, font_color=WHITE, font_size=11 if c == 1 else 10,
                 align="right" if 1 < c < 5 else "left", indent=1 if c == 5 else 0)
    book.ws[SUMMARY].set_row(row - 1, HEADER_HEIGHT)


def _highlight(book: Book, first: int, last: int, col: int, text: str) -> None:
    book.ws[SUMMARY].conditional_format(first - 1, col - 1, last - 1, col - 1, {
        "type": "cell", "criteria": "==", "value": f'"{text}"',
        "format": book.wb.add_format({"bold": True, "font_color": WARNING})})


# Many banks and insurers tag no revenue
def _suits_a_bank(book: Book, item: Trend | RedFlag, ctx: Ctx) -> bool:
    if item.label in ("Revenue", "Revenue growth"):
        formula = item.latest(ctx) if isinstance(item, Trend) else item.figure(ctx)
        if not formula:
            return False
        _, cells = formula
        return book.result(f"=COUNT({','.join(cells)})", SUMMARY) == len(cells)
    return item.label in ("Diluted EPS", "Net income", "Diluted shares (millions)", "Share count growth")


# Returns the row after the table and its notes, as _red_flags does
def _trends(book: Book, header: int, ctx: Ctx, data: CompanyData) -> int:
    _bar(book, header, ["Trends", "Latest", "1 year", "5 years", "Trend"])
    trends = [t for t in TRENDS if not data.financial or _suits_a_bank(book, t, ctx)]
    for r, trend in enumerate(trends, start=header + 1):
        book.put(SUMMARY, r, 1, trend.label)
        book.guarded(SUMMARY, r, 2, *trend.latest(ctx), num_format=trend.fmt, align="right",
                     bold=True)
        for c, col in ((3, ctx.prev), (4, ctx.five_back)):
            book.put(SUMMARY, r, c, num_format=trend.change_fmt, align="right")
            if col:
                book.guarded(SUMMARY, r, c, *trend.change(ctx, col))
        book.put(SUMMARY, r, 5, f"={_direction(trend, r, trend.stable(ctx))}", indent=1)
    end = header + len(trends)
    row_lines(book, SUMMARY, header + 1, end, SUMMARY_COLS)
    _highlight(book, header + 1, end, 5, WEAKENING)
    points, limits = " (pp = percentage points)", "margin 1 pp, shares 2%, net debt 5% of total assets"
    if data.financial:
        points, limits = "", "shares 2%"
    note = (f"Total change, adjusted for share splits{points}. The trend follows the "
            f"5 years, or 1 year if there is no more. Stable = a change of up to 5% ({limits}). Mixed "
            "= the last year points the other way.")
    if any(is_number(book.value(SUMMARY, r, 2)) and book.value(SUMMARY, r, c) in ("", None)
           for r in range(header + 1, end + 1) for c in (3, 4)):
        note += " Empty = no figure to compare with."
    notes = [(note, GREY_NOTE)]
    if _not_comparable(ctx, data):
        changed = ", ".join(f"FY{fy} {change:+.0%}".replace("-", "−")
                            for fy, change in data.revenue_breaks.items())
        notes.append(((f"The 5-year changes are not comparable: revenue was later restated "
                       f"({changed})."), RED_NOTE))
    return _notes(book, end + 1, notes) - 1


def _direction(trend: Trend, row: int, stable: str) -> str:
    latest, one, five = (f"{col}{row}" for col in "BCD")
    better, worse = trend.grew, trend.fell
    if not trend.more_is_better:
        better, worse = worse, better

    def alone(cell: str) -> str:
        return (f'IF({better(cell, stable)},"{IMPROVING}",'
                f'IF({worse(cell, stable)},"{WEAKENING}","{STABLE}"))')

    has_one, has_five = trend.comparable(one), trend.comparable(five)
    opposite = (f"OR(AND({better(one, stable)},{worse(five, stable)}),"
                f"AND({worse(one, stable)},IF({worse(five, stable)},0,1)))")
    neither = f'IF(COUNT({latest})=1,"No comparison","{NO_DATA}")'
    if trend.signs:
        neither = f'IF({one}&{five}="",{neither},"Not comparable ({trend.signs.why})")'
    return (f'IF(AND({has_one},{has_five},{opposite}),"{MIXED}",'
            f'IF({has_five},{alone(five)},IF({has_one},{alone(one)},{neither})))')


def _red_flags(book: Book, header: int, ctx: Ctx, data: CompanyData) -> int:
    _bar(book, header, ["Red flags", "Figure", "Flag if", "Result"])
    checks = [check for check in RED_FLAGS if _applies(book, check, ctx, data)]
    for r, check in enumerate(checks, start=header + 1):
        figure, limit = f"B{r}", f"C{r}"
        all_costs = data.finance_costs and check.label == "Interest coverage"
        book.put(SUMMARY, r, 1, check.label + (" (all finance costs)" if all_costs else ""))
        book.put(SUMMARY, r, 2, num_format=check.fmt, align="right", bold=True)
        if formula := check.figure(ctx):
            book.guarded(SUMMARY, r, 2, *formula)
        book.put(SUMMARY, r, 3, check.limit, num_format=check.limit_fmt, align="right",
                 font_color=GREY)
        if check.raised:
            condition, required = check.raised(ctx, limit)
        else:
            condition, required = f"{figure}{'>' if check.above else '<'}{limit}", [figure]
        book.guarded(SUMMARY, r, 4, f'IF({condition},"{FLAG}","{OK}")', required, f'"{NO_DATA}"',
                     align="right")
    end = header + len(checks)
    row_lines(book, SUMMARY, header + 1, end, SUMMARY_COLS)
    _highlight(book, header + 1, end, 4, FLAG)
    note = "A flag is a reason to look closer, not a verdict."
    if any(book.value(SUMMARY, r, 4) == NO_DATA for r in range(header + 1, end + 1)):
        note += " No data = this check could not be done."
    if len(checks) < len(RED_FLAGS) and not data.financial:
        note += " Checks that do not apply to the company are left out."
    return _notes(book, end + 1, [(note, GREY_NOTE)]) - 1


def _applies(book: Book, check: RedFlag, ctx: Ctx, data: CompanyData) -> bool:
    if data.financial:
        return _suits_a_bank(book, check, ctx)
    if check.label == "Dividends / free cash flow":
        return not data.no_dividend(data.newest)
    if check.label == "Profit from outside operations":
        return (data.get("pretax_income", data.newest) or 1) > 0
    return True
