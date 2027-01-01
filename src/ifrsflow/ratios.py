from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ifrsflow.ltm import QUARTER_DIVIDEND
from ifrsflow.workbook import (
    AMT,
    BALANCE,
    CASHFLOW,
    MULT,
    MULT1,
    PCT,
    PER_SHARE,
    RATIOS,
    VALUATION,
    Book,
)

MIN_PEG_GROWTH = 0.02  # a year; divided by less, P/E is a large number that means nothing


# Cell references for one column of the Ratios or Valuation sheet
@dataclass
class Ctx:
    book: Book
    col: str                  # of this period on the statement sheets
    prev: str | None          # of the previous year, if it is stored
    five_back: str | None     # of five years earlier
    price: str | None = None  # the cell of the price, on the Valuation sheet only
    three_before: tuple[str, ...] = ()  # columns of the three previous years, if stored
    buybacks_unknown: bool = False

    # A figure of this period, and below of the previous year
    def r(self, key: str) -> str:
        if key == "dividends_paid" and "dividends_used" in self.book.rows[CASHFLOW]:
            key = "dividends_used"
        return self.book.ref(key, self.col)

    # Only a few companies have some
    def _if_any(self, key: str) -> str | None:
        return f"N({self.r(key)})" if key in self.book.rows[BALANCE] else None

    def preferred(self) -> str | None:
        return self._if_any("preferred_stock")

    # Preferred stock and shares of subsidiaries that the owners can sell back to the company
    def redeemable(self) -> str | None:
        return self._if_any("temporary_equity")

    def common_equity(self) -> str:
        equity, preferred = self.r("equity_parent"), self.preferred()
        return f"({equity}-{preferred})" if preferred else equity

    def p(self, key: str) -> str:
        return self.book.ref(key, self.prev)

    # Another row of the Valuation sheet, same column
    def v(self, key: str) -> str:
        return self.book.ref(key, self.book.current_col, sheet=VALUATION)


# Gives a formula and the cells it needs, or None if the column has no such figure
Calc = Callable[[Ctx], tuple[str, list[str]] | None]


@dataclass
class Ratio:
    key: str
    section: str
    en: str
    fi: str
    fmt: str
    calc: Calc
    formula_en: str
    formula_fi: str
    tells_en: str


def _div(a: str, b: str) -> Calc:
    return lambda c: (f"{c.r(a)}/{c.r(b)}", [c.r(a), c.r(b)])


# Blank when bottom <= 0: dividing by a loss or by negative equity gives a number that looks fine
# and means nothing
def _positive_div(top: str | Callable[[Ctx], str], bottom_key: str) -> Calc:
    def calc(c: Ctx):
        t, b = c.r(top) if isinstance(top, str) else top(c), c.r(bottom_key)
        return f'IF({b}<=0,"",{t}/{b})', [t, b]
    return calc


# this / previous - 1, blank when the previous year is zero or negative
def _growth(key: str, split_adjusted: bool = False) -> Calc:
    def calc(c: Ctx):
        if not c.prev:
            return None
        now, then = c.r(key), c.p(key)
        if not split_adjusted:
            return f'IF({then}<=0,"",{now}/{then}-1)', [now, then]
        f_now, f_then = c.r("split_factor"), c.p("split_factor")
        return (f'IF({then}<=0,"",({now}/{f_now})/({then}/{f_then})-1)',
                [now, then, f_now, f_then])
    return calc


# The average of the opening and the closing balance, or the closing one alone. Blank when either
# is zero or negative.
def _return_on_average(numerator: str, balance: str) -> Calc:
    def calc(c: Ctx):
        num, cur = c.r(numerator), c.r(balance)
        if not c.prev:
            return f'IF({cur}<=0,"",{num}/{cur})', [num, cur]
        opening = c.p(balance)
        average = f"IF(COUNT({opening})=1,AVERAGE({opening},{cur}),{cur})"
        negative = f"OR({cur}<=0,AND(COUNT({opening})=1,{opening}<=0))"
        return f'IF({negative},"",{num}/{average})', [num, cur]
    return calc


def _roi(c: Ctx):
    pbt, interest = c.r("pretax_income"), c.r("interest_expense")
    te, ibd = c.r("total_equity"), c.r("interest_bearing_debt")
    capital = f"({te}+{ibd})"
    if c.prev:
        pte, pibd = c.p("total_equity"), c.p("interest_bearing_debt")
        capital = f"IF(COUNT({pte},{pibd})=2,AVERAGE({pte}+{pibd},{te}+{ibd}),{te}+{ibd})"
    return f'IF({te}<=0,"",({pbt}+{interest})/{capital})', [pbt, interest, te, ibd]


P, LQ, LV, G = "Profitability", "Liquidity", "Leverage", "Growth"

RATIO_LIST = [
    Ratio("gross_margin", P, "Gross margin", "Myyntikate-%", PCT, _div("gross_profit", "revenue"),
          "Gross profit / Revenue", "Myyntikate / Liikevaihto",
          "Share of sales left after the direct cost of the products sold."),
    Ratio("ebitda_margin", P, "EBITDA margin", "Käyttökate-%", PCT, _div("ebitda", "revenue"),
          "EBITDA / Revenue", "Käyttökate / Liikevaihto",
          "Operating profit before depreciation and amortisation, per unit of sales."),
    Ratio("operating_margin", P, "Operating margin", "Liikevoitto-%", PCT,
          _div("operating_income", "revenue"),
          "Operating income / Revenue", "Liikevoitto / Liikevaihto",
          "Profit from the core business per unit of sales, before financing and taxes."),
    Ratio("net_margin", P, "Net margin", "Nettotulos-%", PCT, _div("net_income", "revenue"),
          "Net income / Revenue", "Tilikauden tulos / Liikevaihto",
          "Share of sales that ends up as profit for the owners."),
    Ratio("roe", P, "Return on equity (ROE)", "Oman pääoman tuotto-% (ROE)", PCT,
          _return_on_average("net_income", "equity_parent"),
          "Net income / average equity of owners of parent (opening and closing)",
          "Tilikauden tulos / emoyhtiön omistajien oma pääoma, vuoden alun ja lopun keskiarvo",
          "Return the company earns on the owners' money. Simplified: no adjustments for taxes "
          "or financial items."),
    Ratio("roa", P, "Return on assets (ROA)", "Kokonaispääoman tuotto-% (ROA)", PCT,
          _return_on_average("net_income", "total_assets"),
          "Net income / average total assets (opening and closing)",
          "Tilikauden tulos / taseen loppusumma, vuoden alun ja lopun keskiarvo",
          "Profit generated from everything the company owns. Simplified: the official Finnish "
          "formula uses profit before finance costs."),
    Ratio("roi", P, "Return on investment (ROI)", "Sijoitetun pääoman tuotto-% (ROI)", PCT, _roi,
          "(Profit before tax + Interest expense) / average (Total equity + Interest-bearing debt)",
          "(Tulos ennen veroja + korkokulut) / keskimääräinen (oma pääoma + korollinen vieras "
          "pääoma)",
          "Return on the capital invested by owners and lenders."),
    Ratio("current_ratio", LQ, "Current ratio", "Current ratio (maksuvalmiussuhde)", MULT,
          _div("current_assets", "current_liabilities"),
          "Current assets / Current liabilities",
          "Lyhytaikaiset varat / Lyhytaikainen vieras pääoma",
          "Can short-term assets cover the debts due within a year? Above 1 means yes."),
    Ratio("quick_ratio", LQ, "Quick ratio", "Quick ratio (happotesti)", MULT,
          lambda c: (f"({c.r('current_assets')}-{c.r('inventories')})/{c.r('current_liabilities')}",
                     [c.r("current_assets"), c.r("inventories"), c.r("current_liabilities")]),
          "(Current assets − Inventories) / Current liabilities",
          "(Lyhytaikaiset varat − vaihto-omaisuus) / Lyhytaikainen vieras pääoma",
          "Can short-term debts be paid without selling inventory? Above 1 means yes."),
    Ratio("equity_ratio", LV, "Equity ratio", "Omavaraisuusaste", PCT,
          _div("total_equity", "total_assets"),
          "Total equity / Total assets", "Oma pääoma / Taseen loppusumma",
          "Share of assets financed by owners rather than creditors. Higher is more solid. "
          "The official Finnish formula first subtracts advances received from total assets; "
          "that is not done here."),
    Ratio("debt_ratio", LV, "Debt ratio", "Vieraan pääoman osuus taseesta", PCT,
          _div("total_liabilities", "total_assets"),
          "Total liabilities / Total assets", "Vieras pääoma / Taseen loppusumma",
          "Share of assets financed with debt and other liabilities."),
    Ratio("liabilities_to_equity", LV, "Liabilities to equity",
          "Vieraan ja oman pääoman suhde", PCT,
          _positive_div("total_liabilities", "total_equity"),
          "Total liabilities / Total equity", "Vieras pääoma / Oma pääoma",
          "All liabilities per unit of equity, including non-interest-bearing ones such as "
          "advances received and trade payables. Not the same as gearing: see Net gearing."),
    Ratio("net_gearing", LV, "Net gearing", "Nettovelkaantumisaste (gearing)", PCT,
          _positive_div("net_debt", "total_equity"),
          "Net debt / Total equity (blank if equity ≤ 0)",
          "Nettovelka / Oma pääoma",
          "Interest-bearing debt less cash and current securities, relative to equity. "
          "Negative = net cash."),
    Ratio("adjusted_net_gearing", LV, "Net gearing, adjusted net debt",
          "Nettovelkaantumisaste, oikaistu nettovelka", PCT,
          _positive_div("adjusted_net_debt", "total_equity"),
          "Adjusted net debt / Total equity (blank if equity ≤ 0)", "",
          "Also counts pension deficits as debt. KONE reports its gearing this way."),
    Ratio("revenue_growth", G, "Revenue growth", "Liikevaihdon kasvu-%", PCT, _growth("revenue"),
          "Revenue this year / Revenue last year − 1", "",
          "How fast sales grow."),
    Ratio("ebitda_growth", G, "EBITDA growth", "Käyttökatteen muutos-%", PCT, _growth("ebitda"),
          "EBITDA this year / EBITDA last year − 1", "",
          "Change in operating profit before depreciation."),
    Ratio("net_income_growth", G, "Net income growth", "Tilikauden tuloksen muutos-%", PCT,
          _growth("net_income"),
          "Net income this year / Net income last year − 1", "",
          "Change in profit. Misleading when last year's profit was negative or near zero."),
    Ratio("total_assets_growth", G, "Total assets growth", "Taseen loppusumman kasvu-%", PCT,
          _growth("total_assets"),
          "Total assets this year / Total assets last year − 1", "",
          "How fast the balance sheet grows."),
]


def _ev(c: Ctx):
    te, ep = c.r("total_equity"), c.r("equity_parent")
    nci = f"IF(COUNT({te},{ep})=2,{te}-{ep},0)"
    others = "".join(f"+{claim}" for claim in (c.preferred(), c.redeemable()) if claim)
    return (f"{c.v('market_cap')}+{c.v('net_debt')}+{nci}{others}",
            [c.v("market_cap"), c.v("net_debt")])


def _pb(c: Ctx):
    cap, equity = c.v("market_cap"), c.common_equity()
    return f'IF({equity}<=0,"",{cap}/{equity})', [cap, c.r("equity_parent")]


def _shareholder_yield(c: Ctx):
    div, buy, mc = c.r("dividends_paid"), c.r("share_buybacks"), c.v("market_cap")
    # a company that tags no buybacks has none, but here the figure could not be calculated
    return f"({div}+N({buy}))/{mc}", [div, mc, *([buy] if c.buybacks_unknown else [])]


def _dividend_yield_now(c: Ctx):
    if c.col != c.book.newest_col or QUARTER_DIVIDEND not in c.book.rows[CASHFLOW]:
        return None
    quarter = c.r(QUARTER_DIVIDEND)
    return f"{quarter}*4/{c.price}", [quarter, c.price]


def _eps_cagr(c: Ctx):
    if not c.five_back:
        return None
    old = c.book.ref("eps_diluted", c.five_back)
    old_f = c.book.ref("split_factor", c.five_back)
    eps, f = c.r("eps_diluted"), c.r("split_factor")
    return (f'IF(OR({eps}<=0,{old}<=0),"",(({eps}/{f})/({old}/{old_f}))^(1/5)-1)',
            [eps, old, f, old_f])


MV, VM, SR, QR, PG = ("Market value", "Valuation multiples", "Shareholder returns",
                      "Quality & risk", "Per-share growth")

VALUATION_LIST = [
    Ratio("price", MV, "Share price", "Osakekurssi", PER_SHARE,
          lambda c: (c.price, [c.price]),
          "Share price from the Market data sheet", "",
          "Closing price at the fiscal year end (Latest column: the latest price, compared with the "
          "newest figures: the last twelve months if there are quarterly reports)."),
    Ratio("market_cap", MV, "Market capitalisation", "Markkina-arvo", AMT,
          lambda c: (f"{c.price}*{c.r('market_cap_shares')}",
                     [c.price, c.r("market_cap_shares")]),
          "Share price × Shares for market cap (millions): shares outstanding, else diluted "
          "shares", "Osakekurssi × ulkona olevat osakkeet (tai laimennettu osakemäärä) (milj.)",
          "What the stock market values the company's equity at."),
    Ratio("net_debt", MV, "Net debt", "Nettovelka", AMT,
          lambda c: (c.r("net_debt"), [c.r("net_debt")]),
          "Interest-bearing debt − Cash − Current securities and deposits (0 if none are reported), "
          "from the Balance sheet",
          "Korollinen vieras pääoma − rahavarat − lyhytaikaiset arvopaperit ja talletukset, "
          "taseesta",
          "Debt left if all cash and current securities were used to repay it. Negative = net cash. "
          "Blank if the total debt or the amount of current securities is not known, and for banks "
          "and insurers. Long-term securities do not count as cash, although some companies, such "
          "as Apple, count them in their own figure."),
    Ratio("ev", MV, "Enterprise value (EV)", "Yritysarvo (EV)", AMT, _ev,
          "Market cap + Net debt + Non-controlling interest (Total equity − Equity of parent) + "
          "Preferred stock + Redeemable stock and minority interests, if any",
          "Markkina-arvo + nettovelka + määräysvallattomien omistajien osuus + etuosakkeet + "
          "lunastettavat osakkeet",
          "Price of the whole business: owners' and lenders' claims together."),
    Ratio("eps", VM, "Diluted EPS", "Tulos/osake (laimennettu)", PER_SHARE,
          lambda c: (c.r("eps_diluted"), [c.r("eps_diluted")]),
          "Diluted EPS from the Cash flow sheet, as first reported", "",
          "Earnings per share, the denominator of P/E. Price = P/E × EPS."),
    Ratio("pe", VM, "P/E", "", MULT1, _positive_div(lambda c: c.price, "eps_diluted"),
          "Share price / Diluted EPS (blank if EPS ≤ 0)",
          "Osakekurssi / laimennettu tulos per osake",
          "How many years of current earnings the share price represents. Lower = cheaper. "
          "P/E is not meaningful when earnings are negative."),
    Ratio("pb", VM, "P/B", "", MULT1, _pb,
          "Market cap / (Equity of owners of parent − Preferred stock, if any); blank if ≤ 0",
          "Markkina-arvo / (emoyhtiön omistajien oma pääoma − etuosakkeet)",
          "Price paid per unit of book equity."),
    Ratio("ps", VM, "P/S", "", MULT1,
          lambda c: (f"{c.v('market_cap')}/{c.r('revenue')}", [c.v("market_cap"), c.r("revenue")]),
          "Market cap / Revenue", "Markkina-arvo / liikevaihto",
          "Price paid per unit of sales."),
    Ratio("ev_ebitda", VM, "EV/EBITDA", "", MULT1,
          _positive_div(lambda c: c.v("ev"), "ebitda"),
          "EV / EBITDA (blank if EBITDA ≤ 0)", "Yritysarvo / käyttökate",
          "Business price relative to operating earnings before depreciation; "
          "independent of debt structure."),
    Ratio("ev_ebit", VM, "EV/EBIT", "", MULT1,
          _positive_div(lambda c: c.v("ev"), "operating_income"),
          "EV / Operating income (blank if ≤ 0)", "Yritysarvo / liikevoitto",
          "Business price relative to operating profit after depreciation."),
    Ratio("ev_sales", VM, "EV/Sales", "", MULT1,
          lambda c: (f"{c.v('ev')}/{c.r('revenue')}", [c.v("ev"), c.r("revenue")]),
          "EV / Revenue", "Yritysarvo / liikevaihto",
          "Business price per unit of sales."),
    Ratio("earnings_yield", VM, "Earnings yield", "Tulostuotto-%", PCT,
          lambda c: (f"{c.r('eps_diluted')}/{c.price}", [c.r("eps_diluted"), c.price]),
          "Diluted EPS / Share price", "Laimennettu tulos per osake / osakekurssi",
          "Earnings per unit of price paid; the inverse of P/E."),
    Ratio("dividend_yield", SR, "Dividend yield", "Osinkotuotto-%", PCT,
          lambda c: (f"{c.r('dividends_per_share')}/{c.price}",
                     [c.r("dividends_per_share"), c.price]),
          "Dividend per share / Share price", "Osinko per osake / osakekurssi",
          "Cash dividend received per unit of price paid."),
    Ratio("dividend_yield_now", SR, "Dividend yield, newest quarter × 4",
          "", PCT, _dividend_yield_now,
          "Dividend per share of the newest quarter × 4 / Share price; Latest column only", "",
          "The yield at the current dividend. Higher than the row above if the dividend has been "
          "raised lately. Blank for companies that do not pay every quarter."),
    Ratio("payout", SR, "Payout ratio", "Osingonjakosuhde", PCT,
          _positive_div("dividends_paid", "net_income"),
          "Dividends paid / Net income. In the last twelve months, dividend per share × average "
          "shares instead of dividends paid if they differ by over 10%",
          "Maksetut osingot / tilikauden tulos",
          "Share of profit paid out as dividends."),
    Ratio("fcf_yield", SR, "FCF yield", "Vapaan kassavirran tuotto-%", PCT,
          lambda c: (f"{c.r('free_cash_flow')}/{c.v('market_cap')}",
                     [c.r("free_cash_flow"), c.v("market_cap")]),
          "Free cash flow / Market cap", "Vapaa kassavirta / markkina-arvo",
          "Free cash the business generates per unit of market value."),
    Ratio("shareholder_yield", SR, "Shareholder yield", "", PCT,
          _shareholder_yield,
          "(Dividends paid, as in the payout ratio, + Buybacks) / Market cap; blank if no "
          "dividends are tagged or the buybacks of the last twelve months cannot be calculated. "
          "Otherwise untagged buybacks count as 0",
          "(Maksetut osingot + takaisinostot) / markkina-arvo",
          "Cash returned to owners through dividends and buybacks, per unit of market value."),
    Ratio("cash_conversion", QR, "Cash conversion", "", PCT,
          _positive_div("free_cash_flow", "net_income"),
          "Free cash flow / Net income", "Vapaa kassavirta / tilikauden tulos",
          "How much of the reported profit turns into free cash. Around 100% or more is healthy."),
    Ratio("interest_coverage", QR, "Interest coverage", "Korkojen kattavuus", MULT1,
          _positive_div("operating_income", "interest_expense"),
          "Operating income / Interest expense", "Liikevoitto / korkokulut",
          "How many times operating profit covers the interest bill. Some IFRS companies tag only "
          "all finance costs, with exchange and hedging losses: then it is lower than from interest "
          "alone, and the Summary's label says so."),
    Ratio("net_debt_ebitda", QR, "Net debt / EBITDA", "Nettovelka / käyttökate", MULT,
          _positive_div(lambda c: c.v("net_debt"), "ebitda"),
          "Net debt / EBITDA (blank if EBITDA ≤ 0)", "",
          "Years of EBITDA needed to repay net debt. Above about 3x is high."),
    Ratio("eps_growth", PG, "EPS growth", "Tulos/osake, muutos-%", PCT,
          _growth("eps_diluted", split_adjusted=True),
          "EPS / previous EPS − 1, both divided by the share-split factor", "",
          "Growth in earnings per share, adjusted for share splits."),
    Ratio("dps_growth", PG, "DPS growth", "Osinko/osake, muutos-%", PCT,
          _growth("dividends_per_share", split_adjusted=True),
          "DPS / previous DPS − 1, both divided by the share-split factor", "",
          "Growth in dividend per share, adjusted for share splits."),
    Ratio("eps_cagr", PG, "EPS CAGR (5 years)", "Tulos/osake, vuosikasvu 5 v. (CAGR)", PCT, _eps_cagr,
          "(EPS / EPS 5 years earlier)^(1/5) − 1, split-adjusted; blank if either is missing or "
          "≤ 0. The last twelve months are compared with the same months 5 years earlier", "",
          "Average yearly EPS growth over five years."),
    Ratio("peg", PG, "PEG", "", PER_SHARE,
          lambda c: (f'IF({c.v("eps_cagr")}<{MIN_PEG_GROWTH},"",{c.v("pe")}/({c.v("eps_cagr")}*100))',
                     [c.v("pe"), c.v("eps_cagr")]),
          f"P/E / (EPS CAGR 5y × 100); blank if CAGR is below {MIN_PEG_GROWTH:.0%}", "",
          "P/E relative to growth. Around 1 or below = growth is cheaply priced."),
]

DERIVED_DEFINITIONS = [
    ("LTM (last twelve months)", "",
     ("Last fiscal year − the same months of last year + this year so far. Balance sheet: the "
      "newest quarterly report. The parts are on the Last 12 months sheet"), "",
     ("The newest full year of business, without waiting for the annual report. Growth in this "
      "column compares with the same months one or five years earlier.")),
    ("EBITDA", "Käyttökate", "Operating income + Depreciation and amortisation",
     "Liikevoitto + poistot", "Operating profit before depreciation and amortisation."),
    ("Free cash flow", "Vapaa kassavirta", "Operating cash flow − Capital expenditure",
     "Liiketoiminnan rahavirta − investoinnit",
     ("Cash left after maintaining and growing the asset base. Capital expenditure is purchases of "
      "property, plant and equipment, and of intangible assets too if the company reports both on "
      "one line (see the Sources sheet). Left blank for banks and insurers.")),
    ("Interest-bearing debt", "Korollinen vieras pääoma",
     ("Sum of the components listed under it on the Balance sheet: borrowings and lease "
      "liabilities, all from one report. If no borrowings are tagged, financial "
      "liabilities stand in for them. Of US companies' leases only finance leases count, not "
      "operating leases. Blank when "
      "part of the debt is tagged in a way the program does not recognise"),
     "Lainat + vuokrasopimusvelat",
     ("Debt that carries interest. The Sources sheet says why it is blank in a year; a partial "
      "sum would look right and be too low.")),
    ("Adjusted net debt", "Oikaistu nettovelka",
     "Net debt + MAX(0, Pension liabilities − Pension assets); items not reported count as 0",
     "Nettovelka + MAX(0, eläkevelvoitteet − eläkesaamiset)",
     ("How KONE reports net debt. The pension items are read from ifrs-full tags only. A pension "
      "surplus is not subtracted.")),
    ("Diluted shares", "Osakkeiden määrä, laimennettu",
     "As reported; where not reported, Net income / Diluted EPS", "",
     ("Average number of shares including dilution. Market capitalisation uses it only when "
      "the shares outstanding are not reported, and not for a year in which the average changed by "
      "over 20%. The calculated count is accurate to the "
      "rounding of EPS.")),
    ("Shares outstanding", "Ulkona olevat osakkeet",
     ("As reported on the report's cover page, or on the balance sheet if the cover has no "
      "total or includes treasury shares (date in the Sources sheet), excluding treasury shares"),
     "Ilman yhtiön hallussa olevia omia osakkeita",
     ("The count market capitalisation is based on, as companies calculate it themselves. "
      "Reported a few weeks after the year end, so buybacks in those weeks are already "
      "deducted. Blank for most ESEF filers, which do not tag it.")),
    ("Share-split factor", "",
     ("Product, from this year on, of the splits found between two reports: EPS as first "
      "reported / the same EPS in the next year's report, where that is a usual split ratio "
      "(2, 3, 4, 10, ... or 1/n) within rounding"), "",
     ("How many of today's shares one share was at the time. Per-share figures are shown as "
     "first reported, matching that year's share price; growth rates divide by this factor.")),
    ("Graham value", "",
     ("Diluted EPS × (8.5 + 2 × growth) × 4.4 / bond yield, with growth and yield in per cent. "
      "Growth = EPS CAGR (5 years), at most the growth cap on the DCF sheet"), "",
     ("Benjamin Graham's rule of thumb for the value of a share. 8.5 is the P/E of a company "
      "that does not grow, and 4.4 the AAA corporate bond yield of his time. It uses past growth, "
      "which may not continue.")),
    ("DCF value", "",
     ("(Present value of 10 years of free cash flow and of the years after them − net debt − "
      "non-controlling interests − preferred and redeemable stock) / shares. Every step is on the DCF sheet"), "",
     ("What the future cash flows are worth today, if the assumptions hold. Small changes in "
      "growth or the discount rate change it a lot. Not suitable for banks.")),
]

# The figures of the Summary that suit a bank or an insurer too
BANK_KEY_FIGURES = {"revenue", "net_income", "total_assets", "total_equity", "roe", "equity_ratio"}
BANK_VALUATION = {"price", "market_cap", "eps", "pe", "pb", "dividend_yield"}

KEY_FIGURES = [
    ("Revenue", None, "revenue", AMT),
    ("EBITDA", None, "ebitda", AMT),
    ("Net income", None, "net_income", AMT),
    ("Total assets", None, "total_assets", AMT),
    ("Total equity", None, "total_equity", AMT),
    ("Net margin", RATIOS, "net_margin", PCT),
    ("ROE", RATIOS, "roe", PCT),
    ("ROI", RATIOS, "roi", PCT),
    ("Equity ratio", RATIOS, "equity_ratio", PCT),
    ("Net gearing", RATIOS, "net_gearing", PCT),
    ("Current ratio", RATIOS, "current_ratio", MULT),
    ("Quick ratio", RATIOS, "quick_ratio", MULT),
]
VALUATION_FIGURES = [
    ("Share price", "price", PER_SHARE),
    ("Market cap", "market_cap", AMT),
    ("EV", "ev", AMT),
    ("Diluted EPS", "eps", PER_SHARE),
    ("P/E", "pe", MULT1),
    ("P/B", "pb", MULT1),
    ("EV/EBITDA", "ev_ebitda", MULT1),
    ("Dividend yield", "dividend_yield", "0.0%"),
    ("FCF yield", "fcf_yield", PCT),
]
