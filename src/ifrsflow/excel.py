"""Excel export: one styled workbook per company.

Sheets: Summary, Income statement, Balance sheet, Cash flow, Ratios, Valuation,
Ratio definitions, Market data, Sources. Every derived number is a live Excel
formula built from a key -> row lookup per sheet (rows shift when items are
added, so no row number is hard-coded). Each formula is also stored with its
result, computed by xlformula, so previews show numbers.
"""
from __future__ import annotations

import csv
import logging
import re
import shutil
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import duckdb
import xlsxwriter
from xlsxwriter.utility import xl_col_to_name, xl_rowcol_to_cell

from ifrsflow.models import Company
from ifrsflow.normalize import COMPANY_DEBT, is_company_specific
from ifrsflow.xlformula import Evaluator, XLError

log = logging.getLogger(__name__)

NAVY, ACCENT, LIGHT, BORDER = "#1F3A5F", "#2E75B6", "#EAF1F8", "#D0D7E2"
GREY, TEXT, WHITE = "#6B7280", "#1F2937", "#FFFFFF"
PALETTE = ["#1F3A5F", "#2E75B6", "#8FB8DE", "#2A9D8F", "#E9A23B"]
GRIDLINE = "#E5E7EB"
INPUT_BLUE, INPUT_FILL = "#0000FF", "#FFF2CC"

AMT = '#,##0_);(#,##0);"–"_)'
PCT = '0.0%_);[Red](0.0%);"–"_)'
MULT = '0.00"x"_);(0.00"x");"–"_)'
MULT1 = '0.0"x"_);(0.0"x");"–"_)'
PER_SHARE = "0.00"
YEAR = "0"
DATE = "yyyy-mm-dd"

SUMMARY, INCOME, BALANCE, CASHFLOW = "Summary", "Income statement", "Balance sheet", "Cash flow"
RATIOS, VALUATION, DEFINITIONS = "Ratios", "Valuation", "Ratio definitions"
MARKET, SOURCES = "Market data", "Sources"
SHEETS = [SUMMARY, INCOME, BALANCE, CASHFLOW, RATIOS, VALUATION, DEFINITIONS, MARKET, SOURCES]
STATEMENTS = (INCOME, BALANCE, CASHFLOW)
TAB_COLOURS = {SUMMARY: NAVY, INCOME: ACCENT, BALANCE: ACCENT, CASHFLOW: ACCENT,
               RATIOS: ACCENT, VALUATION: ACCENT, DEFINITIONS: "#7F8C9D",
               MARKET: "#7F8C9D", SOURCES: "#7F8C9D"}

PER_SHARE_ITEMS = {"eps_diluted", "dividends_per_share", "eps_next"}
FIRST_REPORTED = {"eps_diluted", "dividends_per_share", "shares_diluted_avg"}
BORROWINGS = ["debt_noncurrent", "debt_current", "debt_total", "commercial_paper",
              "short_term_borrowings"]
# Financial liabilities stand in for the borrowings of one side (non-current or
# current) in a year when none of that side's borrowings are tagged.
FIN_LIABILITY_SIDES = {"fin_liab_noncurrent": ["debt_noncurrent", "debt_total"],
                       "fin_liab_current": ["debt_current", "debt_total", "commercial_paper",
                                            "short_term_borrowings"]}
FIN_LIABILITIES = list(FIN_LIABILITY_SIDES)
DEBT_COMPONENTS = [*BORROWINGS, *FIN_LIABILITIES, "lease_noncurrent", "lease_current"]
# Netted in net debt where reported (ifrs-full tags only, see normalize.ITEMS).
NET_DEBT_ITEMS = ["deposits", "pension_liability", "pension_asset"]


def pt_to_px(pt: float) -> int:
    return round(pt * 4 / 3)


# statement rows: (key, English, Finnish, style), style one of
# "" | "total" | "total_light" | "component" | "helper"
INCOME_ROWS = [
    ("revenue", "Revenue", "Liikevaihto", ""),
    ("cost_of_revenue", "Cost of revenue", "Myytyjä suoritteita vastaavat kulut", ""),
    ("gross_profit", "Gross profit", "Myyntikate", "total"),
    ("operating_income", "Operating income (EBIT)", "Liikevoitto (liiketulos)", "total"),
    ("depreciation_amortization", "Depreciation and amortisation", "Poistot", ""),
    ("ebitda", "EBITDA", "Käyttökate", "total"),
    ("interest_expense", "Interest expense", "Korkokulut", ""),
    ("pretax_income", "Profit before tax", "Tulos ennen veroja", ""),
    ("income_tax", "Income tax", "Tuloverot", ""),
    ("net_income", "Net income (owners of parent)", "Tilikauden tulos (emoyhtiön omistajat)",
     "total_light"),
]
COMPONENT_LABELS = {
    "debt_noncurrent": ("of which non-current borrowings", "josta pitkäaikaiset lainat"),
    "debt_current": ("of which current borrowings", "josta lyhytaikaiset lainat"),
    "debt_total": ("of which long-term debt, total", "josta pitkäaikainen velka yhteensä"),
    "commercial_paper": ("of which commercial paper", "josta yritystodistukset"),
    "short_term_borrowings": ("of which short-term borrowings", "josta muut lyhytaikaiset lainat"),
    "lease_noncurrent": ("of which non-current lease liabilities",
                         "josta pitkäaikaiset vuokrasopimusvelat"),
    "lease_current": ("of which current lease liabilities", "josta lyhytaikaiset vuokrasopimusvelat"),
    "fin_liab_noncurrent": (("of which non-current financial liabilities (years with no "
                             "non-current borrowings tagged)"),
                            "josta pitkäaikaiset rahoitusvelat (vuodet ilman lainatietoa)"),
    "fin_liab_current": (("of which current financial liabilities (years with no current "
                          "borrowings tagged)"),
                         "josta lyhytaikaiset rahoitusvelat (vuodet ilman lainatietoa)"),
}
NET_DEBT_LABELS = {
    "deposits": ("Current deposits, loan receivables and investments",
                 "Lyhytaikaiset talletukset, lainasaamiset ja sijoitukset"),
    "pension_liability": ("Defined-benefit pension liabilities", "Eläkevelvoitteet"),
    "pension_asset": ("Defined-benefit pension assets", "Eläkesaamiset"),
}
NET_DEBT_ROW = ("net_debt", "Net debt", "Nettovelka", "total_light")
BALANCE_ROWS = [
    ("cash", "Cash and cash equivalents", "Rahavarat", ""),
    ("inventories", "Inventories", "Vaihto-omaisuus", ""),
    ("current_assets", "Current assets", "Lyhytaikaiset varat", ""),
    ("total_assets", "Total assets", "Varat yhteensä (taseen loppusumma)", "total_light"),
    ("current_liabilities", "Current liabilities", "Lyhytaikainen vieras pääoma", ""),
    ("interest_bearing_debt", "Interest-bearing debt", "Korollinen vieras pääoma", ""),
    # the debt components the company reports are inserted here
    ("total_liabilities", "Total liabilities", "Vieras pääoma yhteensä", "total"),
    ("equity_parent", "Equity, owners of parent", "Emoyhtiön omistajien oma pääoma", ""),
    ("total_equity", "Total equity (incl. NCI)", "Oma pääoma yhteensä", "total"),
    ("total_liabilities_and_equity", "Total liabilities and equity", "Vastattavaa yhteensä",
     "total_light"),
]
CASHFLOW_ROWS = [
    ("operating_cash_flow", "Operating cash flow", "Liiketoiminnan rahavirta", ""),
    ("capex", "Capital expenditure", "Investoinnit käyttöomaisuuteen", ""),
    ("free_cash_flow", "Free cash flow", "Vapaa kassavirta", "total_light"),
    ("dividends_paid", "Dividends paid", "Maksetut osingot", ""),
    ("share_buybacks", "Share buybacks", "Omien osakkeiden takaisinostot", ""),
    ("eps_diluted", "Diluted EPS", "Tulos/osake (laimennettu)", ""),
    ("dividends_per_share", "Dividend per share", "Osinko/osake", ""),
    ("shares_diluted_avg", "Diluted shares (millions)", "Osakkeiden määrä, laimennettu (milj.)", ""),
    ("shares_outstanding", "Shares outstanding after year end (millions)",
     "Ulkona olevat osakkeet tilikauden jälkeen (milj.)", ""),
    ("market_cap_shares", "Shares for market cap (millions)",
     "Markkina-arvon osakemäärä (milj.)", "helper"),
    ("eps_next", "Diluted EPS as shown in next year's report",
     "Tulos/osake seuraavan vuoden raportissa", "helper"),
    ("split_factor", "Share-split factor (today's shares per share then)",
     "Osakesplit-kerroin (nykyisiä osakkeita per silloinen osake)", "helper"),
]


@dataclass
class Ctx:
    """Cell references for one column of the Ratios or Valuation sheet."""
    book: Book
    col: str                  # statement column for this year
    prev: str | None          # previous year's statement column
    cols: list[str]           # all statement year columns, oldest first
    price: str | None = None  # Market data price cell (Valuation only)

    def r(self, key: str) -> str:
        return self.book.ref(key, self.col)

    def p(self, key: str) -> str:
        return self.book.ref(key, self.prev)

    def back(self, key: str, years: int) -> str | None:
        i = self.cols.index(self.col) - years
        return self.book.ref(key, self.cols[i]) if i >= 0 else None

    def v(self, key: str) -> str:
        """Another Valuation row, same column."""
        return self.book.ref(key, self.book.current_col, sheet=VALUATION)


Calc = Callable[[Ctx], "tuple[str, list[str]] | None"]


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
    tells_fi: str


def _div(a: str, b: str) -> Calc:
    return lambda c: (f"{c.r(a)}/{c.r(b)}", [c.r(a), c.r(b)])


def _positive_div(top: Callable[[Ctx], str], bottom_key: str) -> Calc:
    """top / bottom, blank when bottom <= 0: multiples and payout ratios of a loss
    mean nothing."""
    def calc(c: Ctx):
        t, b = top(c), c.r(bottom_key)
        return f'IF({b}<=0,"",{t}/{b})', [t, b]
    return calc


def _over_positive(a: str, b: str) -> Calc:
    return _positive_div(lambda c: c.r(a), b)


def _growth(key: str, split_adjusted: bool = False) -> Calc:
    """this / previous − 1, blank when the previous year is zero or negative.
    Per-share figures are first put on today's share basis."""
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


def _return_on_average(numerator: str, balance: str) -> Calc:
    """numerator / average(opening, closing); without an opening balance, closing only."""
    def calc(c: Ctx):
        cur = c.r(balance)
        avg = cur
        if c.prev:
            avg = f"IF(COUNT({c.p(balance)})=1,AVERAGE({c.p(balance)},{cur}),{cur})"
        return f"{c.r(numerator)}/{avg}", [c.r(numerator), cur]
    return calc


def _roi(c: Ctx):
    pbt, interest = c.r("pretax_income"), c.r("interest_expense")
    te, ibd = c.r("total_equity"), c.r("interest_bearing_debt")
    capital = f"({te}+{ibd})"
    if c.prev:
        pte, pibd = c.p("total_equity"), c.p("interest_bearing_debt")
        capital = f"IF(COUNT({pte},{pibd})=2,AVERAGE({pte}+{pibd},{te}+{ibd}),{te}+{ibd})"
    return f"({pbt}+{interest})/{capital}", [pbt, interest, te, ibd]


P, LQ, LV, G = ("Profitability / Kannattavuus", "Liquidity / Maksuvalmius",
                "Leverage / Vakavaraisuus", "Growth / Kasvu")

RATIO_LIST = [
    Ratio("gross_margin", P, "Gross margin", "Myyntikate-%", PCT, _div("gross_profit", "revenue"),
          "Gross profit / Revenue", "Myyntikate / Liikevaihto",
          "Share of sales left after the direct cost of the products sold.",
          "Kuinka suuri osa liikevaihdosta jää jäljelle myytyjen tuotteiden välittömien "
          "kulujen jälkeen."),
    Ratio("ebitda_margin", P, "EBITDA margin", "Käyttökate-%", PCT, _div("ebitda", "revenue"),
          "EBITDA / Revenue", "Käyttökate / Liikevaihto",
          "Operating profit before depreciation and amortisation, per unit of sales.",
          "Liiketoiminnan tulos ennen poistoja suhteessa liikevaihtoon."),
    Ratio("operating_margin", P, "Operating margin", "Liikevoitto-%", PCT,
          _div("operating_income", "revenue"),
          "Operating income / Revenue", "Liikevoitto / Liikevaihto",
          "Profit from the core business per unit of sales, before financing and taxes.",
          "Varsinaisen liiketoiminnan kannattavuus ennen rahoituseriä ja veroja."),
    Ratio("net_margin", P, "Net margin", "Nettotulos-%", PCT, _div("net_income", "revenue"),
          "Net income / Revenue", "Tilikauden tulos / Liikevaihto",
          "Share of sales that ends up as profit for the owners.",
          "Kuinka suuri osa liikevaihdosta jää lopulta omistajille voitoksi."),
    Ratio("roe", P, "Return on equity (ROE)", "Oman pääoman tuotto-% (ROE)", PCT,
          _return_on_average("net_income", "equity_parent"),
          "Net income / average equity of owners of parent (opening and closing)",
          "Tilikauden tulos / emoyhtiön omistajien oma pääoma, vuoden alun ja lopun keskiarvo",
          "Return the company earns on the owners' money.",
          "Kuinka hyvin yritys tuottaa omistajien sijoittamalle pääomalle. "
          "Yksinkertaistettu: ei verojen tai rahoituserien oikaisuja."),
    Ratio("roa", P, "Return on assets (ROA)", "Kokonaispääoman tuotto-% (ROA)", PCT,
          _return_on_average("net_income", "total_assets"),
          "Net income / average total assets (opening and closing)",
          "Tilikauden tulos / taseen loppusumma, vuoden alun ja lopun keskiarvo",
          "Profit generated from everything the company owns.",
          "Kuinka paljon tulosta yritys saa aikaan kaikilla varoillaan. Yksinkertaistettu: "
          "virallisessa ROA:ssa osoittajana on tulos ennen rahoituskuluja."),
    Ratio("roi", P, "Return on investment (ROI)", "Sijoitetun pääoman tuotto-% (ROI)", PCT, _roi,
          "(Profit before tax + Interest expense) / average (Total equity + Interest-bearing debt)",
          "(Tulos ennen veroja + korkokulut) / keskimääräinen (oma pääoma + korollinen vieras "
          "pääoma)",
          "Return on the capital invested by owners and lenders.",
          "Kuinka hyvin yritys tuottaa omistajien ja lainanantajien sijoittamalle pääomalle."),
    Ratio("current_ratio", LQ, "Current ratio", "Current ratio (maksuvalmiussuhde)", MULT,
          _div("current_assets", "current_liabilities"),
          "Current assets / Current liabilities",
          "Lyhytaikaiset varat / Lyhytaikainen vieras pääoma",
          "Can short-term assets cover the debts due within a year? Above 1 means yes.",
          "Riittävätkö lyhytaikaiset varat vuoden sisällä erääntyviin velkoihin? "
          "Yli 1 = riittävät."),
    Ratio("quick_ratio", LQ, "Quick ratio", "Quick ratio (happotesti)", MULT,
          lambda c: (f"({c.r('current_assets')}-{c.r('inventories')})/{c.r('current_liabilities')}",
                     [c.r("current_assets"), c.r("inventories"), c.r("current_liabilities")]),
          "(Current assets − Inventories) / Current liabilities",
          "(Lyhytaikaiset varat − vaihto-omaisuus) / Lyhytaikainen vieras pääoma",
          "Can short-term debts be paid without selling inventory? Above 1 means yes.",
          "Riittävätkö rahoitusomaisuus ja saamiset lyhytaikaisiin velkoihin ilman varastoa? "
          "Yli 1 = riittävät."),
    Ratio("equity_ratio", LV, "Equity ratio", "Omavaraisuusaste", PCT,
          _div("total_equity", "total_assets"),
          "Total equity / Total assets", "Oma pääoma / Taseen loppusumma",
          "Share of assets financed by owners rather than creditors. Higher is more solid.",
          "Kuinka suuri osa varoista on rahoitettu omalla pääomalla. Mitä suurempi, sitä "
          "vakavaraisempi. (Virallisessa kaavassa saadut ennakot vähennetään taseen "
          "loppusummasta; sitä ei tässä tehdä.)"),
    Ratio("debt_ratio", LV, "Debt ratio", "Vieraan pääoman osuus taseesta", PCT,
          _div("total_liabilities", "total_assets"),
          "Total liabilities / Total assets", "Vieras pääoma / Taseen loppusumma",
          "Share of assets financed with debt and other liabilities.",
          "Kuinka suuri osa varoista on rahoitettu vieraalla pääomalla."),
    Ratio("liabilities_to_equity", LV, "Liabilities to equity",
          "Vieraan ja oman pääoman suhde", PCT,
          _div("total_liabilities", "total_equity"),
          "Total liabilities / Total equity", "Vieras pääoma / Oma pääoma",
          "All liabilities per unit of equity, including non-interest-bearing ones such as "
          "advances received and trade payables. Not the same as gearing: see Net gearing.",
          "Kaikki velat, myös korottomat (saadut ennakot, ostovelat), suhteessa omaan pääomaan. "
          "Ei ole velkaantumisaste (gearing): katso Nettovelkaantumisaste."),
    Ratio("net_gearing", LV, "Net gearing", "Nettovelkaantumisaste (gearing)", PCT,
          _div("net_debt", "total_equity"),
          "Net debt (Balance sheet) / Total equity",
          "Nettovelka (tase) / Oma pääoma",
          "Interest-bearing debt net of cash, deposits and pension items, relative to "
          "equity: the usual meaning of gearing. Negative = net cash.",
          "Korolliset velat vähennettynä rahavaroilla suhteessa omaan pääomaan; tavallinen "
          "velkaantumisaste. Negatiivinen = nettokassa."),
    Ratio("revenue_growth", G, "Revenue growth", "Liikevaihdon kasvu-%", PCT, _growth("revenue"),
          "Revenue this year / Revenue last year − 1",
          "Liikevaihto tänä vuonna / liikevaihto edellisenä vuonna − 1",
          "How fast sales grow.", "Kuinka nopeasti myynti kasvaa."),
    Ratio("ebitda_growth", G, "EBITDA growth", "Käyttökatteen muutos-%", PCT, _growth("ebitda"),
          "EBITDA this year / EBITDA last year − 1",
          "Käyttökate tänä vuonna / edellisen vuoden käyttökate − 1",
          "Change in operating profit before depreciation.",
          "Käyttökatteen muutos edellisestä vuodesta."),
    Ratio("net_income_growth", G, "Net income growth", "Tilikauden tuloksen muutos-%", PCT,
          _growth("net_income"),
          "Net income this year / Net income last year − 1",
          "Tilikauden tulos tänä vuonna / edellisen vuoden tulos − 1",
          "Change in profit. Misleading when last year's profit was negative or near zero.",
          "Tuloksen muutos. Harhaanjohtava, jos edellisen vuoden tulos oli negatiivinen tai "
          "lähellä nollaa."),
    Ratio("total_assets_growth", G, "Total assets growth", "Taseen loppusumman kasvu-%", PCT,
          _growth("total_assets"),
          "Total assets this year / Total assets last year − 1",
          "Taseen loppusumma tänä vuonna / edellisen vuoden loppusumma − 1",
          "How fast the balance sheet grows.", "Kuinka nopeasti yrityksen tase kasvaa."),
]


def _ev(c: Ctx):
    te, ep = c.r("total_equity"), c.r("equity_parent")
    nci = f"IF(COUNT({te},{ep})=2,{te}-{ep},0)"
    return f"{c.v('market_cap')}+{c.v('net_debt')}+{nci}", [c.v("market_cap"), c.v("net_debt")]


def _shareholder_yield(c: Ctx):
    div, buy, mc = c.r("dividends_paid"), c.r("share_buybacks"), c.v("market_cap")
    return f'IF(COUNT({div},{buy})=0,"",(N({div})+N({buy}))/{mc})', [mc]


def _eps_cagr(c: Ctx):
    old, old_f = c.back("eps_diluted", 5), c.back("split_factor", 5)
    if old is None:
        return None
    eps, f = c.r("eps_diluted"), c.r("split_factor")
    return (f'IF(OR({eps}<=0,{old}<=0),"",(({eps}/{f})/({old}/{old_f}))^(1/5)-1)',
            [eps, old, f, old_f])


MV, VM, SR, QR, PG = ("Market value / Markkina-arvostus",
                      "Valuation multiples / Arvostuskertoimet",
                      "Shareholder returns / Osakkeenomistajan tuotto",
                      "Quality & risk / Laatu ja riski",
                      "Per-share growth / Osakekohtainen kasvu")

VALUATION_LIST = [
    Ratio("price", MV, "Share price (FY end)", "Osakekurssi (tilikauden lopussa)", PER_SHARE,
          lambda c: (c.price, [c.price]),
          "Share price from the Market data sheet", "Osakekurssi Market data -välilehdeltä",
          "Closing price at the fiscal year end (Latest column: the latest price).",
          "Päätöskurssi tilikauden lopussa (Latest-sarake: viimeisin kurssi)."),
    Ratio("market_cap", MV, "Market capitalisation", "Markkina-arvo", AMT,
          lambda c: (f"{c.price}*{c.r('market_cap_shares')}",
                     [c.price, c.r("market_cap_shares")]),
          "Share price × Shares for market cap (millions): shares outstanding, else diluted "
          "shares", "Osakekurssi × ulkona olevat osakkeet (tai laimennettu osakemäärä) (milj.)",
          "What the stock market values the company's equity at.",
          "Mihin osakemarkkinat arvostavat yhtiön oman pääoman."),
    Ratio("net_debt", MV, "Net debt", "Nettovelka", AMT,
          lambda c: (c.r("net_debt"), [c.r("net_debt")]),
          "Net debt from the Balance sheet: Interest-bearing debt + net pension deficit − "
          "Cash − current deposits, loan receivables and investments",
          "Nettovelka taseelta: korollinen vieras pääoma + eläkevaje − rahavarat − "
          "lyhytaikaiset talletukset ja lainasaamiset",
          "Debt left if all cash were used to repay it. Negative = net cash.",
          "Velka, joka jää, jos kaikki rahavarat käytetään lainojen maksuun. "
          "Negatiivinen = nettokassa."),
    Ratio("ev", MV, "Enterprise value (EV)", "Yritysarvo (EV)", AMT, _ev,
          "Market cap + Net debt + Non-controlling interest (Total equity − Equity of parent)",
          "Markkina-arvo + nettovelka + määräysvallattomien omistajien osuus",
          "Price of the whole business: owners' and lenders' claims together.",
          "Koko liiketoiminnan hinta: omistajien ja lainanantajien osuudet yhteensä."),
    Ratio("eps", VM, "Diluted EPS", "Tulos/osake (laimennettu)", PER_SHARE,
          lambda c: (c.r("eps_diluted"), [c.r("eps_diluted")]),
          "Diluted EPS from the Cash flow sheet, as first reported",
          "Laimennettu tulos per osake Cash flow -välilehdeltä, alkuperäisenä",
          "Earnings per share, the denominator of P/E. Price = P/E × EPS.",
          "Osakekohtainen tulos, P/E-luvun nimittäjä. Kurssi = P/E × tulos/osake."),
    Ratio("pe", VM, "P/E", "P/E-luku", MULT1, _positive_div(lambda c: c.price, "eps_diluted"),
          "Share price / Diluted EPS (blank if EPS ≤ 0)",
          "Osakekurssi / laimennettu tulos per osake (tyhjä, jos tulos ≤ 0)",
          "How many years of current earnings the share price represents. Lower = cheaper. "
          "P/E is not meaningful when earnings are negative.",
          "Kuinka monen vuoden tulosta osakkeen hinta vastaa. Pienempi = edullisempi. "
          "P/E ei ole mielekäs, jos tulos on negatiivinen."),
    Ratio("pb", VM, "P/B", "P/B-luku", MULT1,
          lambda c: (f"{c.v('market_cap')}/{c.r('equity_parent')}",
                     [c.v("market_cap"), c.r("equity_parent")]),
          "Market cap / Equity of owners of parent",
          "Markkina-arvo / emoyhtiön omistajien oma pääoma",
          "Price paid per unit of book equity.",
          "Kuinka monta kertaa kirjanpidon oma pääoma osakkeista maksetaan."),
    Ratio("ps", VM, "P/S", "P/S-luku", MULT1,
          lambda c: (f"{c.v('market_cap')}/{c.r('revenue')}", [c.v("market_cap"), c.r("revenue")]),
          "Market cap / Revenue", "Markkina-arvo / liikevaihto",
          "Price paid per unit of sales.", "Kuinka monta kertaa liikevaihto osakkeista maksetaan."),
    Ratio("ev_ebitda", VM, "EV/EBITDA", "EV/EBITDA", MULT1,
          _positive_div(lambda c: c.v("ev"), "ebitda"),
          "EV / EBITDA (blank if EBITDA ≤ 0)", "Yritysarvo / käyttökate (tyhjä, jos ≤ 0)",
          "Business price relative to operating earnings before depreciation; "
          "independent of debt structure.",
          "Yritysarvo suhteessa käyttökatteeseen; ei riipu rahoitusrakenteesta."),
    Ratio("ev_ebit", VM, "EV/EBIT", "EV/EBIT", MULT1,
          _positive_div(lambda c: c.v("ev"), "operating_income"),
          "EV / Operating income (blank if ≤ 0)", "Yritysarvo / liikevoitto (tyhjä, jos ≤ 0)",
          "Business price relative to operating profit after depreciation.",
          "Yritysarvo suhteessa liikevoittoon (poistojen jälkeen)."),
    Ratio("ev_sales", VM, "EV/Sales", "EV/Liikevaihto", MULT1,
          lambda c: (f"{c.v('ev')}/{c.r('revenue')}", [c.v("ev"), c.r("revenue")]),
          "EV / Revenue", "Yritysarvo / liikevaihto",
          "Business price per unit of sales.", "Yritysarvo suhteessa liikevaihtoon."),
    Ratio("earnings_yield", VM, "Earnings yield", "Tulostuotto-%", PCT,
          lambda c: (f"{c.r('eps_diluted')}/{c.price}", [c.r("eps_diluted"), c.price]),
          "Diluted EPS / Share price", "Laimennettu tulos per osake / osakekurssi",
          "Earnings per unit of price paid; the inverse of P/E.",
          "Tulos suhteessa osakkeen hintaan; P/E-luvun käänteisluku."),
    Ratio("dividend_yield", SR, "Dividend yield", "Osinkotuotto-%", PCT,
          lambda c: (f"{c.r('dividends_per_share')}/{c.price}",
                     [c.r("dividends_per_share"), c.price]),
          "Dividend per share / Share price", "Osinko per osake / osakekurssi",
          "Cash dividend received per unit of price paid.",
          "Kuinka paljon osinkoa saa suhteessa osakkeen hintaan."),
    Ratio("payout", SR, "Payout ratio", "Osingonjakosuhde", PCT,
          _over_positive("dividends_paid", "net_income"),
          "Dividends paid / Net income", "Maksetut osingot / tilikauden tulos",
          "Share of profit paid out as dividends.",
          "Kuinka suuri osa tuloksesta jaetaan osinkoina."),
    Ratio("fcf_yield", SR, "FCF yield", "Vapaan kassavirran tuotto-%", PCT,
          lambda c: (f"{c.r('free_cash_flow')}/{c.v('market_cap')}",
                     [c.r("free_cash_flow"), c.v("market_cap")]),
          "Free cash flow / Market cap", "Vapaa kassavirta / markkina-arvo",
          "Free cash the business generates per unit of market value.",
          "Kuinka paljon vapaata kassavirtaa yritys tuottaa suhteessa markkina-arvoonsa."),
    Ratio("shareholder_yield", SR, "Shareholder yield", "Osakkeenomistajan kokonaistuotto-%", PCT,
          _shareholder_yield,
          "(Dividends paid + Buybacks) / Market cap",
          "(Maksetut osingot + takaisinostot) / markkina-arvo",
          "Cash returned to owners through dividends and buybacks, per unit of market value.",
          "Osinkoina ja takaisinostoina omistajille palautettu raha suhteessa markkina-arvoon."),
    Ratio("cash_conversion", QR, "Cash conversion", "Kassavirtakonversio", PCT,
          _over_positive("free_cash_flow", "net_income"),
          "Free cash flow / Net income", "Vapaa kassavirta / tilikauden tulos",
          "How much of the reported profit turns into free cash. Around 100% or more is healthy.",
          "Kuinka suuri osa tuloksesta muuttuu vapaaksi kassavirraksi. Noin 100 % tai yli "
          "on terve."),
    Ratio("interest_coverage", QR, "Interest coverage", "Korkojen kattavuus", MULT1,
          _div("operating_income", "interest_expense"),
          "Operating income / Interest expense", "Liikevoitto / korkokulut",
          "How many times operating profit covers the interest bill.",
          "Kuinka moninkertaisesti liikevoitto kattaa korkokulut."),
    Ratio("net_debt_ebitda", QR, "Net debt / EBITDA", "Nettovelka / käyttökate", MULT,
          lambda c: (f"{c.v('net_debt')}/{c.r('ebitda')}", [c.v("net_debt"), c.r("ebitda")]),
          "Net debt / EBITDA", "Nettovelka / käyttökate",
          "Years of EBITDA needed to repay net debt. Above about 3x is high.",
          "Kuinka monen vuoden käyttökatteella nettovelka maksettaisiin. Yli noin 3 on korkea."),
    Ratio("eps_growth", PG, "EPS growth", "Tulos/osake muutos-%", PCT,
          _growth("eps_diluted", split_adjusted=True),
          "EPS / previous EPS − 1, both divided by the share-split factor",
          "Tulos/osake / edellisen vuoden tulos/osake − 1, osakesplitit huomioiden",
          "Growth in earnings per share, adjusted for share splits.",
          "Osakekohtaisen tuloksen kasvu osakesplitit huomioiden."),
    Ratio("dps_growth", PG, "DPS growth", "Osinko/osake muutos-%", PCT,
          _growth("dividends_per_share", split_adjusted=True),
          "DPS / previous DPS − 1, both divided by the share-split factor",
          "Osinko/osake / edellisen vuoden osinko/osake − 1, osakesplitit huomioiden",
          "Growth in dividend per share, adjusted for share splits.",
          "Osakekohtaisen osingon kasvu osakesplitit huomioiden."),
    Ratio("eps_cagr", PG, "EPS CAGR (5 years)", "Tulos/osake kasvu, 5 v. CAGR", PCT, _eps_cagr,
          "(EPS / EPS 5 years earlier)^(1/5) − 1, split-adjusted; blank if fewer than 6 years "
          "or either EPS ≤ 0",
          "(Tulos/osake / tulos/osake 5 v. sitten)^(1/5) − 1, splitit huomioiden; tyhjä, jos "
          "vuosia on alle 6 tai jompikumpi ≤ 0",
          "Average yearly EPS growth over five years.",
          "Osakekohtaisen tuloksen keskimääräinen vuosikasvu viiden vuoden aikana."),
    Ratio("peg", PG, "PEG", "PEG-luku", PER_SHARE,
          lambda c: (f'IF({c.v("eps_cagr")}<=0,"",{c.v("pe")}/({c.v("eps_cagr")}*100))',
                     [c.v("pe"), c.v("eps_cagr")]),
          "P/E / (EPS CAGR 5y × 100); blank if CAGR ≤ 0",
          "P/E / (tulos/osake 5 v. CAGR × 100); tyhjä, jos CAGR ≤ 0",
          "P/E relative to growth. Around 1 or below = growth is cheaply priced.",
          "P/E suhteessa kasvuun. Noin 1 tai alle = kasvu on edullisesti hinnoiteltu."),
]

DERIVED_DEFINITIONS = [
    ("EBITDA", "Käyttökate", "Operating income + Depreciation and amortisation",
     "Liikevoitto + poistot", "Operating profit before depreciation and amortisation.",
     "Liiketoiminnan tulos ennen poistoja."),
    ("Free cash flow", "Vapaa kassavirta", "Operating cash flow − Capital expenditure",
     "Liiketoiminnan rahavirta − investoinnit", ("Cash left after maintaining and growing the "
     "asset base."), "Raha, joka jää jäljelle investointien jälkeen."),
    ("Interest-bearing debt", "Korollinen vieras pääoma",
     ("Borrowings (non-current + current, else long-term debt total) + "
     "short-term borrowings (else commercial paper) + lease liabilities, as reported. With no "
     "borrowings tagged on one side (non-current or current) in a year, that side's financial "
     "liabilities stand in for them. "
     "Blank in a year with no long-term debt figure if other years have one"),
     ("Lainat (pitkä- ja lyhytaikaiset, muuten pitkäaikainen velka yhteensä) + "
     "muut lyhytaikaiset lainat (muuten yritystodistukset) + vuokrasopimusvelat; jos pitkä- tai "
     "lyhytaikaisia lainoja ei ole merkitty, niiden sijaan saman puolen rahoitusvelat"),
     "Debt that carries interest. The components are listed under it on the Balance sheet.",
     "Velka, josta maksetaan korkoa. Erittely on taseessa rivin alla."),
    ("Net debt", "Nettovelka",
     ("Interest-bearing debt + MAX(0, Pension liabilities − Pension assets) − Cash − "
      "Current deposits, loan receivables and investments; items not reported count as 0. "
      "Blank if interest-bearing debt or cash is blank"),
     ("Korollinen vieras pääoma + MAX(0, eläkevelvoitteet − eläkesaamiset) − rahavarat − "
      "lyhytaikaiset talletukset, lainasaamiset ja sijoitukset"),
     ("Follows how IFRS filers such as KONE report it. Only ifrs-full tags are read for the "
      "deposit and pension items, so for US filers net debt is debt − cash. A net pension "
      "surplus is not subtracted. Deposits may come from the broader 'other current "
      "financial assets' tag (see the Sources sheet)."),
     ("Kuten IFRS-yhtiöt (esim. KONE) sen raportoivat. Eläkeylijäämää ei vähennetä.")),
    ("Diluted shares", "Osakkeiden määrä, laimennettu",
     "As reported; where not reported, Net income / Diluted EPS",
     "Raportoitu; jos ei raportoitu, tilikauden tulos / laimennettu tulos per osake",
     ("Average number of shares including dilution. Market capitalisation uses it only when "
      "the shares outstanding are not reported. The calculated count is accurate to the "
      "rounding of EPS."),
     ("Laimennettu keskimääräinen osakemäärä; markkina-arvo käyttää sitä, jos ulkona olevien "
      "osakkeiden määrää ei ole raportoitu.")),
    ("Shares outstanding", "Ulkona olevat osakkeet",
     ("As reported on the annual report's cover page (date in the Sources sheet), excluding "
      "treasury shares"), "Vuosiraportin kansilehdeltä, ilman omia osakkeita",
     ("The count market capitalisation is based on, as companies calculate it themselves. "
      "Reported a few weeks after the year end, so buybacks in those weeks are already "
      "deducted. Blank for most ESEF filers, which do not tag it."),
     "Osakemäärä, jolla markkina-arvo lasketaan, kuten yhtiöt itse laskevat sen."),
    ("Share-split factor", "Osakesplit-kerroin",
     ("Product, from this year on, of (EPS as first reported / the same EPS in the next "
     "year's report), where that ratio is within 5% of a split ratio (2, 2.5, 3, 4, ... or 1/n)"),
     ("Tulo tästä vuodesta eteenpäin luvuista (tulos/osake alkuperäisenä / sama luku seuraavan "
     "vuoden raportissa), kun suhde on splitin kokoinen"),
     ("How many of today's shares one share was at the time. Per-share figures are shown as "
     "first reported, matching that year's share price; growth rates divide by this factor."),
     ("Montako nykyistä osaketta yksi silloinen osake vastaa. Osakekohtaiset luvut näytetään "
     "alkuperäisinä, jolloin ne vastaavat saman vuoden kurssia; kasvuprosentit oikaistaan "
     "tällä kertoimella.")),
]

KEY_FIGURES = [
    ("Revenue / Liikevaihto", None, "revenue", AMT),
    ("EBITDA / Käyttökate", None, "ebitda", AMT),
    ("Net income / Tilikauden tulos", None, "net_income", AMT),
    ("Total assets / Taseen loppusumma", None, "total_assets", AMT),
    ("Total equity / Oma pääoma", None, "total_equity", AMT),
    ("Net margin / Nettotulos-%", RATIOS, "net_margin", PCT),
    ("ROE / Oman pääoman tuotto-%", RATIOS, "roe", PCT),
    ("ROI / Sijoitetun pääoman tuotto-%", RATIOS, "roi", PCT),
    ("Equity ratio / Omavaraisuusaste", RATIOS, "equity_ratio", PCT),
    ("Net gearing / Nettovelkaantumisaste", RATIOS, "net_gearing", PCT),
    ("Current ratio", RATIOS, "current_ratio", MULT),
    ("Quick ratio", RATIOS, "quick_ratio", MULT),
]
VALUATION_FIGURES = [
    ("Share price / Osakekurssi", "price", PER_SHARE),
    ("Market cap / Markkina-arvo", "market_cap", AMT),
    ("EV / Yritysarvo", "ev", AMT),
    ("Diluted EPS / Tulos/osake", "eps", PER_SHARE),
    ("P/E", "pe", MULT1),
    ("P/B", "pb", MULT1),
    ("EV/EBITDA", "ev_ebitda", MULT1),
    ("Dividend yield / Osinkotuotto-%", "dividend_yield", PCT),
    ("FCF yield / Vapaan kassavirran tuotto-%", "fcf_yield", PCT),
]


@dataclass
class CompanyData:
    years: list[int]
    values: dict[str, dict[int, float]]   # item -> fiscal year -> value in display units
    year_end: dict[int, date]
    currency: str
    sources: list[tuple]
    notes: list[str] = field(default_factory=list)


def _display(item: str, value: float) -> float:
    """Amounts and share counts in millions; per-share figures as they are."""
    return value if item in PER_SHARE_ITEMS else value / 1e6


_FACT_COLUMNS = ("fiscal_year, period_end, item, value, unit, source_tag, filing_id, form, "
                 "filed_date")


def load_company(con: duckdb.DuckDBPyConnection, company_id: str, years: int) -> CompanyData:
    """Latest (restated) values per fiscal year, except per-share figures and the
    diluted share count, which are taken as first reported in the year's own report,
    so they match the share price of that time. A year with no report of its own
    (the earliest ESEF years) uses the earliest report that shows it as a comparative."""
    latest = con.execute(
        f"SELECT {_FACT_COLUMNS} FROM financials_latest WHERE company_id = ? "
        "ORDER BY fiscal_year, period_end", [company_id]).fetchall()
    versions = con.execute(
        f"SELECT {_FACT_COLUMNS}, is_comparative FROM financials_versions WHERE company_id = ? "
        "AND item IN ('eps_diluted', 'dividends_per_share', 'shares_diluted_avg')",
        [company_id]).fetchall()
    # preferred version last: comparatives from the latest-filed to the earliest, then
    # the year's own report (its latest amendment wins)
    versions.sort(key=lambda r: (r[0], r[1], not r[9], r[8] if not r[9] else -r[8].toordinal()))
    first_reported = [r[:9] for r in versions]
    # EPS of year t as printed among the comparatives of the report for year t + 1
    next_report = con.execute(
        "SELECT v.fiscal_year, v.period_end, 'eps_next', v.value, v.unit, v.source_tag, "
        "v.filing_id, v.form, v.filed_date FROM financials_versions v "
        "JOIN filings f USING (filing_id) WHERE v.company_id = ? AND v.item = 'eps_diluted' "
        "AND f.fiscal_year = v.fiscal_year + 1 ORDER BY v.fiscal_year, v.filed_date",
        [company_id]).fetchall()

    values: dict[str, dict[int, float]] = {}
    facts: dict[tuple[int, str], tuple] = {}
    year_end: dict[int, date] = {}
    for row in latest:
        fy, period_end, item = row[0], row[1], row[2]
        if item in FIRST_REPORTED:
            continue
        if "/" not in row[4] and row[4] != "shares":  # money items define the fiscal years
            year_end[fy] = max(year_end.get(fy, period_end), period_end)
        values.setdefault(item, {})[fy] = _display(item, row[3])
        facts[(fy, item)] = row
    for row in [*first_reported, *next_report]:  # a later re-filing replaces the earlier
        fy, item = row[0], row[2]
        values.setdefault(item, {})[fy] = _display(item, row[3])
        facts[(fy, item)] = row

    kept = sorted(year_end)[-years:]
    money = Counter(r[4] for r in latest if "/" not in r[4] and r[4] != "shares")
    data = CompanyData(kept, values, year_end, money.most_common(1)[0][0] if money else "",
                       [facts[k] for k in sorted(facts) if k[0] in kept])
    derived = [fy for fy in kept if fy not in values.get("shares_diluted_avg", {})
               and fy in values.get("eps_diluted", {})]
    if derived:
        data.notes.append(
            f"Diluted share count not reported for {', '.join(map(str, derived))}: calculated as "
            "net income / diluted EPS, accurate to the rounding of EPS. / Osakemäärä laskettu: "
            "tilikauden tulos / laimennettu tulos per osake.")
    if not any(fy in values.get("inventories", {}) for fy in kept):
        values["inventories"] = {fy: 0.0 for fy in kept}
        data.notes.append("No inventory tag was reported in any year, so Inventories is shown "
                          "as 0 (Quick ratio equals Current ratio). / Vaihto-omaisuutta ei "
                          "raportoitu minään vuonna, joten se on 0.")
    return data


class PriceFileError(ValueError):
    """The --prices CSV cannot be read."""


def load_prices(path: Path | None) -> dict[str, dict]:
    """CSV columns: fiscal_year (a year or 'latest'), price, currency, source,
    retrieved (YYYY-MM-DD), and optionally fx_rate (price currency -> statement
    currency) and split_since_report (on the 'latest' row, e.g. 10 for 10:1).
    Semicolon-separated files may use a decimal comma."""
    if not path:
        return {}
    text = Path(path).read_text(encoding="utf-8-sig")
    if text.lower().startswith("sep="):  # Excel's separator hint, as in the template
        text = text.split("\n", 1)[1] if "\n" in text else ""
    header = next(iter(text.splitlines()), "")
    delimiter = ";" if header.count(";") > header.count(",") else ","

    def number(row, key, line):
        raw = (row.get(key) or "").strip().replace(" ", "")
        if not raw:
            return None
        if delimiter == ";":
            raw = raw.replace(",", ".")
        try:
            return float(raw)
        except ValueError:
            raise PriceFileError(f"{path}, line {line}: {key} {raw!r} is not a number "
                                 "(write 1234.56)") from None

    out = {}
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    missing = {"fiscal_year", "price"} - set(reader.fieldnames or [])
    if missing:
        raise PriceFileError(f"{path}: missing column(s) {', '.join(sorted(missing))}; "
                             "expected fiscal_year,price,currency,source,retrieved")
    for line, row in enumerate(reader, start=2):
        key = (row.get("fiscal_year") or "").strip().lower()
        if key != "latest" and not key.isdigit():
            raise PriceFileError(f"{path}, line {line}: fiscal_year must be a year or "
                                 f"'latest', not {key!r}")
        retrieved = (row.get("retrieved") or "").strip()
        try:
            retrieved_date = date.fromisoformat(retrieved) if retrieved else None
        except ValueError:
            raise PriceFileError(f"{path}, line {line}: retrieved {retrieved!r} must be "
                                 "YYYY-MM-DD") from None
        out[key] = {
            "price": number(row, "price", line),
            "currency": (row.get("currency") or "").strip().upper(),
            "source": (row.get("source") or "").strip(),
            "retrieved": retrieved_date,
            "fx_rate": number(row, "fx_rate", line),
            "split": number(row, "split_since_report", line),
        }
    return out


PRICE_COLUMNS = ["fiscal_year", "fiscal_year_end", "price", "currency", "source", "retrieved",
                 "fx_rate", "split_since_report"]


def write_price_template(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                         years: int = 10) -> Path:
    """A prices file to fill in: one row per fiscal year with its year-end date (the
    day whose closing price is wanted), and a 'latest' row. Not overwritten."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} already exists")
    data = load_company(con, company.company_id, years)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write("sep=,\r\n")  # so that Excel splits the columns in any locale
        w = csv.writer(fh)
        w.writerow(PRICE_COLUMNS)
        for fy in data.years:
            w.writerow([fy, data.year_end[fy].isoformat(), "", data.currency, "", "", "", ""])
        w.writerow(["latest", "", "", data.currency, "", "", "", ""])
    return path


class Book:
    """Collects cells (value or formula, plus style) and writes them on close,
    after computing every formula's result."""

    def __init__(self, path: Path) -> None:
        self.wb = xlsxwriter.Workbook(str(path), {
            "default_format_properties": {"font_name": "Calibri", "font_size": 10}})
        self.ws = {name: self.wb.add_worksheet(name) for name in SHEETS}
        self.cells: dict[tuple[str, int, int], list] = {}  # (sheet, row, col) -> [value, style]
        self.rows: dict[str, dict[str, int]] = {name: {} for name in SHEETS}
        self.year_cols: list[str] = []
        self.current_col: str | None = None
        self._formats: dict = {}
        self._results: dict = {}
        for name, ws in self.ws.items():
            ws.hide_gridlines(2)
            ws.set_tab_color(TAB_COLOURS[name])

    def ref(self, key: str, col: str, sheet: str | None = None) -> str:
        if sheet is None:
            sheet = next(s for s in STATEMENTS if key in self.rows[s])
        return f"'{sheet}'!{col}{self.rows[sheet][key]}"

    def put(self, sheet: str, row: int, col: int, value=None, **style) -> None:
        cell = self.cells.setdefault((sheet, row, col), [None, {}])
        if value is not None:
            cell[0] = value
        cell[1].update(style)

    def style(self, sheet: str, row: int, cols: range, **style) -> None:
        for c in cols:
            self.put(sheet, row, c, **style)

    def guarded(self, sheet, row, col, expr, required, fallback='""', **style) -> None:
        """=IF(COUNT(inputs)<N, fallback, IFERROR(expr, fallback)): an empty input gives
        a blank, never Excel's empty-cell-as-zero result."""
        required = list(dict.fromkeys(required))
        formula = (f"=IF(COUNT({','.join(required)})<{len(required)},{fallback},"
                   f"IFERROR({expr},{fallback}))") if required else f"={expr}"
        self.put(sheet, row, col, formula, **style)

    def _format(self, style: dict):
        key = tuple(sorted(style.items()))
        if key not in self._formats:
            self._formats[key] = self.wb.add_format(
                {"font_name": "Calibri", "font_size": 10, "font_color": TEXT,
                 "valign": "vcenter", **style})
        return self._formats[key]

    def value(self, sheet: str, row: int, col: int):
        cell = self.cells.get((sheet, row, col))
        if cell is None:
            return None
        v = cell[0]
        if isinstance(v, str) and v.startswith("="):
            key = (sheet, row, col)
            if key not in self._results:
                self._results[key] = XLError("#REF!")  # circular reference guard
                self._results[key] = Evaluator(self.value).evaluate(v, sheet)
            return self._results[key]
        return v

    def close(self) -> list[tuple[str, str, str]]:
        """Write all cells; returns any formula whose result is an Excel error."""
        errors = []
        for (sheet, row, col), (v, style) in sorted(self.cells.items()):
            ws, fmt, r, c = self.ws[sheet], self._format(style), row - 1, col - 1
            if isinstance(v, str) and v.startswith("="):
                result = self.value(sheet, row, col)
                if isinstance(result, XLError):
                    errors.append((sheet, xl_rowcol_to_cell(r, c), result.code))
                    result = result.code
                ws.write_formula(r, c, v, fmt, "" if result is None else result)
            elif isinstance(v, date):
                ws.write_datetime(r, c, v, fmt)
            elif v is None:
                ws.write_blank(r, c, None, fmt)
            else:
                ws.write(r, c, v, fmt)
        self.wb.close()
        _mark_blank_results(Path(self.wb.filename))
        return errors


_BLANK_RESULT = re.compile(r'<c (r="[A-Z]+\d+"(?: s="\d+")?)><f>((?:(?!</f>).)*)</f><v></v></c>')


def _mark_blank_results(path: Path) -> None:
    """XlsxWriter stores an empty formula result without a type, and previews then
    show 0. Mark those results as (empty) text, which is what Excel itself writes."""
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = _BLANK_RESULT.sub(r'<c \1 t="str"><f>\2</f><v></v></c>',
                                         data.decode()).encode()
            dst.writestr(info, data)
    shutil.move(tmp, path)


def _title(book: Book, sheet: str, title: str, subtitle: str) -> None:
    book.put(sheet, 1, 1, title, bold=True, font_size=18, font_color=NAVY)
    book.ws[sheet].set_row(0, 30)
    book.put(sheet, 2, 1, subtitle, italic=True, font_size=9, font_color=GREY)
    book.ws[sheet].set_row(2, 8)


def _header_row(book: Book, sheet: str, row: int, labels: list, numeric_from: int = 3) -> None:
    for i, label in enumerate(labels, start=1):
        book.put(sheet, row, i, label, bold=True, font_color=WHITE, bg_color=NAVY,
                 align="right" if i >= numeric_from else "left",
                 num_format=YEAR if isinstance(label, int) else "General")
    book.ws[sheet].set_row(row - 1, 22)


def _row_lines(book: Book, sheet: str, first: int, last: int, ncols: int,
               height: int | None = 18) -> None:
    """Thin separators between body rows and a medium navy line under the last row."""
    for r in range(first, last + 1):
        line = ({"bottom": 2, "bottom_color": NAVY} if r == last
                else {"bottom": 1, "bottom_color": BORDER})
        book.style(sheet, r, range(1, ncols + 1), **line)
        if height:
            book.ws[sheet].set_row(r - 1, height)


def _table_columns(book: Book, sheet: str, ncols: int, width: int = 62) -> None:
    ws = book.ws[sheet]
    ws.set_column_pixels(0, 0, pt_to_px(190))
    ws.set_column_pixels(1, 1, pt_to_px(200))
    ws.set_column_pixels(2, 1 + ncols, pt_to_px(width))
    ws.freeze_panes(4, 2)


def _statement_formulas(book: Book, data: CompanyData) -> dict:
    """key -> f(column index) -> (expression, required refs, fallback), or None to
    write the reported value instead."""
    cols = book.year_cols

    def r(key, j):
        return book.ref(key, cols[j])

    def gross_profit(j):
        if data.years[j] in data.values.get("gross_profit", {}):
            return None
        return (f"{r('revenue', j)}-{r('cost_of_revenue', j)}",
                [r("revenue", j), r("cost_of_revenue", j)], '""')

    def interest_bearing_debt(j):
        comps = {k: r(k, j) for k in DEBT_COMPONENTS if k in book.rows[BALANCE]}
        if not comps:
            return '""', [], '""'
        split = [comps[k] for k in ("debt_noncurrent", "debt_current") if k in comps]
        long_term = [*split, *([comps["debt_total"]] if "debt_total" in comps else [])]
        terms = []
        if split and "debt_total" in comps:
            terms.append(f"IF(COUNT({','.join(split)})>0,{'+'.join(f'N({x})' for x in split)},"
                         f"N({comps['debt_total']}))")
        elif long_term:
            terms.extend(f"N({x})" for x in long_term)
        cp, stb = comps.get("commercial_paper"), comps.get("short_term_borrowings")
        if cp and stb:  # short-term borrowings usually include commercial paper
            terms.append(f"IF(COUNT({stb})=1,N({stb}),N({cp}))")
        elif cp or stb:
            terms.append(f"N({cp or stb})")
        terms.extend(f"N({comps[k]})" for k in ("lease_noncurrent", "lease_current") if k in comps)
        # financial liabilities, only where that side has no borrowings this year
        for fin, borrowings in FIN_LIABILITY_SIDES.items():
            if fin in comps:
                present = [comps[k] for k in borrowings if k in comps]
                terms.append(f"IF(COUNT({','.join(present)})>0,0,N({comps[fin]}))" if present
                             else f"N({comps[fin]})")
        # Blank when nothing is reported that year, and when a company that reports
        # long-term debt in other years has none this year: a partial sum would mislead.
        needed = ([*long_term, *(comps[k] for k in FIN_LIABILITIES if k in comps)]
                  or list(comps.values()))
        return f'IF(COUNT({",".join(needed)})=0,"",{"+".join(terms)})', [], '""'

    def net_debt(j):
        ibd, cash = r("interest_bearing_debt", j), r("cash", j)
        expr = f"{ibd}-{cash}"
        rows = book.rows[BALANCE]
        if "pension_liability" in rows:  # net deficit only; a surplus is not cash
            pa = f"-N({r('pension_asset', j)})" if "pension_asset" in rows else ""
            expr += f"+MAX(0,N({r('pension_liability', j)}){pa})"
        if "deposits" in rows:
            expr += f"-N({r('deposits', j)})"
        return expr, [ibd, cash], '""'

    def shares_diluted_avg(j):
        """Where the share count is not tagged: net income / diluted EPS."""
        if data.years[j] in data.values.get("shares_diluted_avg", {}):
            return None
        ni, eps = r("net_income", j), r("eps_diluted", j)
        return f"{ni}/{eps}", [ni, eps], '""'

    def total_liabilities(j):
        if data.years[j] in data.values.get("total_liabilities", {}):
            return None
        tle, te = r("total_liabilities_and_equity", j), r("total_equity", j)
        return f"{tle}-{te}", [tle, te], '""'

    def split_factor(j):
        """Snap the EPS ratio between two reports to a split ratio (n:1, 3:2 or 1:n)."""
        if j == len(cols) - 1:
            return "1", [], "1"
        eps, nxt = r("eps_diluted", j), r("eps_next", j)
        x = f"({eps}/{nxt})"
        halves = f"(ROUND(2*{x},0)/2)"
        whole_inv = f"ROUND(1/{x},0)"
        step = (f"IFERROR(IF(COUNT({eps},{nxt})<2,1,"
                f"IF({x}>=1.45,IF(ABS({x}/{halves}-1)<0.05,{halves},1),"
                f"IF(AND({x}>0,{x}<=0.69),IF(ABS({x}*{whole_inv}-1)<0.05,1/{whole_inv},1),1))),1)")
        return f"{step}*{r('split_factor', j + 1)}", [], "1"

    return {
        "gross_profit": gross_profit,
        "ebitda": lambda j: (f"{r('operating_income', j)}+{r('depreciation_amortization', j)}",
                             [r("operating_income", j), r("depreciation_amortization", j)], '""'),
        "interest_bearing_debt": interest_bearing_debt,
        "net_debt": net_debt,
        "total_liabilities": total_liabilities,
        "shares_diluted_avg": shares_diluted_avg,
        "market_cap_shares": lambda j: (
            (f'IF(COUNT({r("shares_outstanding", j)})=1,{r("shares_outstanding", j)},'
             f'{r("shares_diluted_avg", j)})'), [], '""'),
        "free_cash_flow": lambda j: (f"{r('operating_cash_flow', j)}-{r('capex', j)}",
                                     [r("operating_cash_flow", j), r("capex", j)], '""'),
        "split_factor": split_factor,
    }


def _statement(book: Book, sheet: str, rows: list[tuple], data: CompanyData, formulas: dict,
               subtitle: str) -> None:
    _title(book, sheet, sheet, subtitle)
    _header_row(book, sheet, 4, ["Item", "Suomeksi", *data.years])
    for key, en, fi, kind in rows:
        r = book.rows[sheet][key]
        total = kind.startswith("total")
        minor = kind in ("component", "helper")
        fill = {"bg_color": LIGHT} if kind == "total_light" else {}
        top = {"top": 1, "top_color": NAVY} if total else {}
        muted = {"italic": True, "font_color": GREY} if minor else {}
        indent = {"indent": 1} if minor else {}
        book.put(sheet, r, 1, en, bold=total, **fill, **top, **muted, **indent)
        book.put(sheet, r, 2, fi, italic=True, font_color=GREY, **fill, **top, **indent)
        fmt = PER_SHARE if key in PER_SHARE_ITEMS else MULT if key == "split_factor" else AMT
        for j, fy in enumerate(data.years):
            style = dict(num_format=fmt, align="right", bold=total, **fill, **top, **muted)
            built = formulas[key](j) if key in formulas else None
            if built:
                book.guarded(sheet, r, 3 + j, *built, **style)
            else:
                book.put(sheet, r, 3 + j, data.values.get(key, {}).get(fy), **style)
    _row_lines(book, sheet, 5, 4 + len(rows), 2 + len(data.years))
    _table_columns(book, sheet, len(data.years))


def _ratio_sheet(book: Book, sheet: str, ratios: list[Ratio], title: str, subtitle: str,
                 headers: list, contexts: list[Ctx]) -> None:
    _title(book, sheet, title, subtitle)
    _header_row(book, sheet, 4, ["Ratio", "Tunnusluku", *headers])
    ncols = 2 + len(headers)
    row, section = 5, None
    for ratio in ratios:  # layout first: formulas may refer to rows further down
        if ratio.section != section:
            section = ratio.section
            book.style(sheet, row, range(1, ncols + 1), bg_color=LIGHT)
            book.put(sheet, row, 1, section, bold=True, font_color=NAVY)
            row += 1
        book.rows[sheet][ratio.key] = row
        row += 1
    for ratio in ratios:
        r = book.rows[sheet][ratio.key]
        book.put(sheet, r, 1, ratio.en, indent=1)
        book.put(sheet, r, 2, ratio.fi, italic=True, font_color=GREY, indent=1)
        for j, ctx in enumerate(contexts):
            book.current_col = xl_col_to_name(2 + j)
            built = ratio.calc(ctx)
            style = {"num_format": ratio.fmt, "align": "right"}
            if built:
                book.guarded(sheet, r, 3 + j, *built, **style)
            else:
                book.put(sheet, r, 3 + j, **style)
    _row_lines(book, sheet, 5, row - 1, ncols)
    _table_columns(book, sheet, len(headers), width=62 if sheet == RATIOS else 74)


def _definitions(book: Book) -> None:
    s = DEFINITIONS
    _title(book, s, "How the ratios are calculated / Miten tunnusluvut lasketaan",
           "Average = (opening + closing balance) / 2; the first year uses the closing balance. "
           "Growth rates, payout ratio and cash conversion are blank when the base is zero or "
           "negative. Kasvuprosentit, osingonjakosuhde ja kassavirtakonversio jäävät tyhjiksi, "
           "jos vertailuluku on nolla tai negatiivinen. Keskiarvo = (vuoden alku + loppu) / 2; "
           "ensimmäisenä vuonna käytetään vuoden lopun arvoa.")
    _header_row(book, s, 4, ["Ratio", "Tunnusluku", "Formula", "Kaava", "What it tells",
                             "Mitä se kertoo"], numeric_from=99)
    entries = [(x.en, x.fi, x.formula_en, x.formula_fi, x.tells_en, x.tells_fi)
               for x in [*RATIO_LIST, *VALUATION_LIST]] + DERIVED_DEFINITIONS
    for i, entry in enumerate(entries, start=5):
        for j, text in enumerate(entry, start=1):
            finnish = j in (2, 4, 6)
            book.put(s, i, j, text, text_wrap=True, valign="top", bold=j == 1, italic=finnish,
                     font_color=GREY if finnish else TEXT)
    _row_lines(book, s, 5, 4 + len(entries), 6, height=None)  # autofit heights
    for c, w in enumerate([130, 150, 190, 190, 230, 260]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(w))
    book.ws[s].freeze_panes(4, 0)


def _market_data(book: Book, data: CompanyData, prices: dict) -> None:
    s, ccy = MARKET, data.currency
    _title(book, s, "Market data / Markkinatiedot",
           "Share prices are inputs (blue cells): type them in, or pass --prices. They are not "
           "in XBRL and are never estimated. Osakekurssit syötetään sinisiin soluihin.")
    _header_row(book, s, 4, ["Fiscal year", "Fiscal year end", "Share price at FY end",
                             "Currency", "Source", "Retrieved", f"FX rate to {ccy}",
                             f"Price in {ccy}", "Split since last report"])
    keys = [str(fy) for fy in data.years] + ["latest"]
    for i, key in enumerate(keys):
        r = 5 + i
        book.rows[s][key] = r
        p = prices.get(key, {})
        is_latest = key == "latest"
        book.put(s, r, 1, "Latest" if is_latest else int(key), num_format=YEAR, align="left",
                 bold=is_latest)
        book.put(s, r, 2, None if is_latest else data.year_end.get(int(key)), num_format=DATE,
                 align="left")
        price_style = {"font_color": INPUT_BLUE, "align": "right", "num_format": PER_SHARE}
        if p.get("price") is None:
            price_style["bg_color"] = INPUT_FILL
        book.put(s, r, 3, p.get("price"), **price_style)
        book.put(s, r, 4, p.get("currency") or ccy, font_color=INPUT_BLUE)
        book.put(s, r, 5, p.get("source") or None, font_color=INPUT_BLUE)
        book.put(s, r, 6, p.get("retrieved"), font_color=INPUT_BLUE, num_format=DATE)
        book.put(s, r, 7, p.get("fx_rate"), font_color=INPUT_BLUE, num_format="0.0000",
                 align="right")
        price, currency, fx, split = f"C{r}", f"D{r}", f"G{r}", f"I{r}"
        converted = f'IF({currency}="{ccy}",{price},IF(COUNT({fx})<1,"",{price}*{fx}))'
        if is_latest:  # a price after a split, put back on the last report's share basis
            book.put(s, r, 9, p.get("split"), font_color=INPUT_BLUE, num_format="0.##",
                     align="right")
            converted = f'IF(COUNT({split})=1,{converted}*{split},{converted})'
        book.put(s, r, 8, f'=IF(COUNT({price})<1,"",{converted})', num_format=PER_SHARE,
                 align="right")
    _row_lines(book, s, 5, 4 + len(keys), 9)
    last = 6 + len(keys)
    for i, note in enumerate([
            ("Use the closing price as traded on that day (not split-adjusted), so it matches "
            "the per-share figures as first reported. / Käytä toteutunutta päätöskurssia, ei "
            "splitillä oikaistua."),
            (f"A price in another currency than {ccy} needs the FX rate (1 unit of the price "
             f"currency in {ccy})."),
            ("Latest row: if the shares were split after the last annual report, enter the "
            "split (e.g. 10 for 10:1) under 'Split since last report'.")]):
        book.put(s, last + i, 1, note, italic=True, font_color=GREY, font_size=9)
    for c, w in enumerate([70, 90, 120, 60, 240, 80, 90, 90, 110]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(w))
    book.ws[s].freeze_panes(4, 0)


def _sources(book: Book, data: CompanyData) -> None:
    s = SOURCES
    book.put(s, 1, 1, "Where each number comes from / Lähteet", bold=True, font_size=18,
             font_color=NAVY)
    book.ws[s].set_row(0, 30)
    book.ws[s].set_row(1, 8)
    _header_row(book, s, 3, ["Fiscal year", "Period end", "Item", "Value (units)", "Currency",
                             "XBRL tag", "Filing", "Form", "Filed"], numeric_from=4)
    r = 4
    for fy, period_end, item, value, unit, tag, filing, form, filed in data.sources:
        cells = [(fy, {"num_format": YEAR, "align": "left"}), (period_end, {"num_format": DATE}),
                 (item, {}), (value, {"num_format": "#,##0.00" if "/" in unit else "#,##0"}),
                 (unit, {}), (tag, {"font_color": GREY}), (filing, {"font_color": GREY}),
                 (form, {}), (filed, {"num_format": DATE})]
        for c, (v, st) in enumerate(cells, start=1):
            book.put(s, r, c, v, bottom=1, bottom_color=BORDER, **st)
        r += 1
    for note in data.notes:
        r += 1
        book.put(s, r, 1, f"Note: {note}", italic=True, font_color=GREY)
    for c, w in enumerate([70, 80, 170, 110, 55, 400, 190, 45, 75]):
        book.ws[s].set_column_pixels(c, c, pt_to_px(w))
    book.ws[s].freeze_panes(3, 0)


def _chart_style(chart, title: str) -> None:
    chart.set_title({"name": title, "name_font": {"name": "Calibri", "size": 12, "bold": True,
                                                  "color": NAVY}})
    chart.set_chartarea({"border": {"none": True}})
    chart.set_legend({"position": "bottom", "font": {"name": "Calibri", "size": 9}})


def _axis(extra: dict | None = None, gridlines: bool = True) -> dict:
    axis = {"num_font": {"name": "Calibri", "size": 9}, "line": {"color": BORDER}}
    if gridlines:
        axis["major_gridlines"] = {"visible": True, "line": {"color": GRIDLINE}}
    return {**axis, **(extra or {})}


def _line_series(chart, sheet: str, row: int, ncols: int, colour: str) -> None:
    chart.add_series({"name": [sheet, row - 1, 0],
                      "categories": [sheet, 3, 2, 3, 1 + ncols],
                      "values": [sheet, row - 1, 2, row - 1, 1 + ncols],
                      "line": {"color": colour, "width": 2},
                      "marker": {"type": "circle", "size": 5, "fill": {"color": colour},
                                 "border": {"color": colour}}})


def _summary(book: Book, company: Company, data: CompanyData, latest_col: str) -> None:
    s, ws = SUMMARY, book.ws[SUMMARY]
    fy, last = data.years[-1], book.year_cols[-1]
    for c, w in enumerate([200, 105, 14, 14, 14, 14, 14, 170, 80]):
        ws.set_column_pixels(c, c, pt_to_px(w))

    book.put(s, 1, 1, company.name, bold=True, font_size=24, font_color=NAVY)
    ws.set_row(0, 36)
    book.put(s, 2, 1, '="Financial summary  ·  FY"&B9&"  ·  "&B7&"  ·  "&B8',
             italic=True, font_color=GREY)
    ws.set_row(1, 20)
    card = [("Company id", company.company_id), ("Ticker", company.ticker or ""),
            ("LEI", company.lei or ""), ("Country", company.country or ""),
            ("Accounting standard", company.accounting_standard or ""),
            ("Currency", f"{data.currency} millions"), ("Latest fiscal year", fy)]
    for i, (label, value) in enumerate(card, start=3):
        line = {"bottom": 1, "bottom_color": BORDER}
        book.put(s, i, 1, label, font_color=GREY, **line)
        book.put(s, i, 2, value, bold=True, align="right", **line,
                 **({"num_format": YEAR} if i == 9 else {}))

    def block(header: int, title: str, items: list[tuple[str, str, str]], light_from: int) -> int:
        book.style(s, header, range(1, 3), bg_color=NAVY)
        book.put(s, header, 1, title, bold=True, font_color=WHITE, font_size=11)
        ws.set_row(header - 1, 22)
        for i, (label, ref, fmt) in enumerate(items):
            r = header + 1 + i
            light = {"bg_color": LIGHT} if i >= light_from else {}
            line = {"bottom": 1, "bottom_color": NAVY if i == len(items) - 1 else BORDER}
            book.put(s, r, 1, label, **light, **line)
            book.guarded(s, r, 2, ref, [ref], bold=True, align="right", num_format=fmt,
                         **light, **line)
            ws.set_row(r - 1, 18)
        return header + 1 + len(items)

    key_items = [(label, book.ref(key, last, sheet), fmt) for label, sheet, key, fmt in KEY_FIGURES]
    after_key = block(11, f"Key figures FY{fy} / Avainluvut", key_items, light_from=5)
    value_items = [(label, book.ref(key, latest_col, VALUATION), fmt)
                   for label, key, fmt in VALUATION_FIGURES]
    after_value = block(after_key + 1, "Valuation (latest) / Arvostus", value_items, light_from=0)
    m = book.rows[MARKET]["latest"]
    md = f"'{MARKET}'!"
    book.put(s, after_value, 1,
             f'=IF(COUNT({md}C{m})<1,"No latest share price yet: enter it on the Market data '
             f'sheet.",IF(COUNT({md}H{m})<1,"The latest price is in "&{md}D{m}&": enter the FX '
             f'rate on the Market data sheet.","Price as of "&IF(COUNT({md}F{m})=1,TEXT({md}F{m},"yyyy-mm-dd"),'
             f'"(date not given)")&", source: "&{md}E{m}))',
             italic=True, font_color=GREY, font_size=8)
    gaps = f"'{VALUATION}'!{latest_col}{book.rows[VALUATION]['missing_inputs']}"
    book.put(s, after_value + 1, 1, f'=IF({gaps}="","","Blank because: "&{gaps})',
             italic=True, font_color="#9C2A00", font_size=8)

    # chart data (H:I), formulas into the statements
    book.style(s, 1, range(8, 10), bg_color=LIGHT)
    book.put(s, 1, 8, f"Chart data FY{fy} (formulas)", bold=True, font_color=NAVY)

    def b(key):
        return book.ref(key, last)

    def reported(key):
        return fy in data.values.get(key, {})

    # total liabilities is a formula (L&E − equity) where it is not reported
    noncurrent = (f"{b('total_liabilities')}-{b('current_liabilities')}",
                  [b("total_liabilities"), b("current_liabilities")])
    has_cost = reported("cost_of_revenue")
    operating = (f"{b('revenue')}-{b('cost_of_revenue')}-{b('operating_income')}" if has_cost
                 else f"{b('revenue')}-{b('operating_income')}")
    blocks = [
        ("Assets / Varat", [
            ("Current assets", b("current_assets"), [b("current_assets")]),
            ("Non-current assets", f"{b('total_assets')}-{b('current_assets')}",
             [b("total_assets"), b("current_assets")])]),
        ("Funding / Rahoitus", [
            ("Current liabilities", b("current_liabilities"), [b("current_liabilities")]),
            ("Non-current liabilities", *noncurrent),
            ("Equity", b("total_equity"), [b("total_equity")])]),
        ("Where revenue went / Liikevaihdon jakautuminen", [
            *([("Cost of revenue", b("cost_of_revenue"), [b("cost_of_revenue")])]
              if has_cost else []),
            ("Operating expenses" if has_cost else "Operating costs", operating,
             [b("revenue"), b("operating_income")]
             + ([b("cost_of_revenue")] if has_cost else [])),
            ("Financial and other items", f"{b('operating_income')}-{b('pretax_income')}",
             [b("operating_income"), b("pretax_income")]),
            ("Income tax", b("income_tax"), [b("income_tax")]),
            ("Profit for the year", f"{b('pretax_income')}-{b('income_tax')}",
             [b("pretax_income"), b("income_tax")])]),
    ]
    line = {"bottom": 1, "bottom_color": BORDER}
    pies, r = [], 2
    for title, slices in blocks:
        book.put(s, r, 8, title, bold=True, font_color=NAVY, **line)
        book.put(s, r, 9, **line)
        first = r + 1
        for label, expr, required in slices:
            r += 1
            book.put(s, r, 8, label, font_color=GREY, **line)
            book.guarded(s, r, 9, f"MAX(0,{expr})", required, fallback="0", num_format=AMT,
                         align="right", font_color=GREY, **line)
        pies.append((first, r))
        r += 1
    book.put(s, r, 8, "Negative slices are shown as 0 (MAX(0, ...)); see the statements.",
             italic=True, font_color=GREY, font_size=8)
    if not reported("operating_income"):  # e.g. banks: no meaningful revenue split
        pies = pies[:2]

    # charts header bar, then the grid below it
    bar = max(after_value + 2, r + 2)
    book.style(s, bar, range(1, 10), bg_color=NAVY)
    book.put(s, bar, 1, "Charts / Kaaviot", bold=True, font_color=WHITE, font_size=11)
    ws.set_row(bar - 1, 22)
    total, gap = 625.0, 10.0

    def place(chart, x, y, w, h):
        chart.set_size({"width": pt_to_px(w), "height": pt_to_px(h)})
        ws.insert_chart(f"A{bar + 1}", chart,
                        {"x_offset": pt_to_px(x), "y_offset": pt_to_px(y), "object_position": 3})

    w3 = (total - 2 * gap) / 3
    pie_titles = [f"Assets FY{fy}", f"Funding FY{fy}", f"Where revenue went FY{fy}"]
    for i, (first, end) in enumerate(pies):
        chart = book.wb.add_chart({"type": "pie"})
        chart.add_series({
            "categories": [s, first - 1, 7, end - 1, 7],
            "values": [s, first - 1, 8, end - 1, 8],
            "points": [{"fill": {"color": PALETTE[k % len(PALETTE)]},
                        "border": {"color": WHITE}} for k in range(end - first + 1)],
            "data_labels": {"percentage": True, "value": False,
                            "font": {"name": "Calibri", "size": 9, "bold": True,
                                     "color": WHITE}},
        })
        _chart_style(chart, pie_titles[i])
        place(chart, i * (w3 + gap), gap, w3, 230)

    n = len(data.years)
    y2, w2 = gap + 230 + gap, (total - gap) / 2
    bars = book.wb.add_chart({"type": "column"})
    for key, colour in (("revenue", NAVY), ("net_income", "#2A9D8F")):
        rr = book.rows[INCOME][key]
        bars.add_series({"name": [INCOME, rr - 1, 0], "categories": [INCOME, 3, 2, 3, 1 + n],
                         "values": [INCOME, rr - 1, 2, rr - 1, 1 + n],
                         "fill": {"color": colour}, "border": {"none": True}, "gap": 60})
    _chart_style(bars, f"Revenue and net income ({data.currency} bn)")
    bars.set_y_axis(_axis({"display_units": "thousands", "display_units_visible": False,
                           "num_format": "0"}))
    bars.set_x_axis(_axis(gridlines=False))
    place(bars, 0, y2, w2, 260)

    lines = book.wb.add_chart({"type": "line"})
    for key, colour in (("gross_margin", "#1F3A5F"), ("operating_margin", "#2E75B6"),
                        ("net_margin", "#2A9D8F"), ("equity_ratio", "#E9A23B")):
        _line_series(lines, RATIOS, book.rows[RATIOS][key], n, colour)
    _chart_style(lines, "Margins and equity ratio")
    lines.set_y_axis(_axis({"num_format": "0%"}))
    lines.set_x_axis(_axis(gridlines=False))
    lines.show_blanks_as("gap")
    place(lines, w2 + gap, y2, w2, 260)

    pe = book.wb.add_chart({"type": "line"})
    for key, colour in (("pe", "#1F3A5F"), ("ev_ebitda", "#E9A23B")):
        _line_series(pe, VALUATION, book.rows[VALUATION][key], n, colour)
    _chart_style(pe, "P/E and EV/EBITDA")
    pe.set_y_axis(_axis({"num_format": '0"x"'}))
    pe.set_x_axis(_axis(gridlines=False))
    pe.show_blanks_as("gap")
    place(pe, 0, y2 + 260 + gap, total, 240)

    # Last: the navy line under the subtitle across A2:I2, over any other border there.
    book.style(s, 2, range(1, 10), bottom=2, bottom_color=NAVY)


def _company_debt_tag(data: CompanyData, fy: int) -> str | None:
    """The company-specific tag that holds the year's borrowings, if any."""
    return next((row[5] for row in data.sources
                 if row[0] == fy and row[2] == COMPANY_DEBT), None)


def _missing_inputs(book: Book, data: CompanyData, ctx: Ctx, price_key: str, fy: int) -> str:
    """A formula listing the inputs a blank valuation ratio lacks in this column, built
    from the cells themselves, so it follows prices typed into the workbook too."""
    m = book.rows[MARKET][price_key]
    price, ccy, converted = (f"'{MARKET}'!{c}{m}" for c in "CDH")
    when = "latest" if price_key == "latest" else "year-end"

    def blank(key):
        return f"COUNT({ctx.r(key)})<1"

    tag = _company_debt_tag(data, fy)
    if tag is None:
        debt = "no interest-bearing debt tagged"
    elif is_company_specific(tag):
        debt = f"interest-bearing debt only in company-specific tags ({tag})"
    else:
        debt = f"borrowings only partly tagged ({tag}), so not summed"
    eps, ebitda = ctx.r("eps_diluted"), ctx.r("ebitda")
    parts = [
        (f'IF(COUNT({price})<1,"; no {when} share price",'
        f'IF(COUNT({converted})<1,"; no FX rate for the "&{ccy}&" price",""))'),
        (f'IF({blank("eps_diluted")},"; no diluted EPS (P/E, earnings yield)",'
        f'IF({eps}<=0,"; EPS ≤ 0 (P/E left blank)",""))'),
        (f'IF({blank("market_cap_shares")},"; no share count (market cap, EV, P/B, P/S, '
        f'yields)","")'),
        f'IF({blank("interest_bearing_debt")},"; {debt} (net debt, EV)","")',
        f'IF({blank("cash")},"; no cash figure (net debt, EV)","")',
        (f'IF({blank("ebitda")},"; no EBITDA: "&IF({blank("operating_income")},'
        f'"operating income","depreciation and amortisation")&" not reported (EV/EBITDA)",'
        f'IF({ebitda}<=0,"; EBITDA ≤ 0 (EV/EBITDA left blank)",""))'),
        f'IF({blank("dividends_per_share")},"; no dividend per share (dividend yield)","")',
        f'IF({blank("equity_parent")},"; no equity of owners of parent (P/B)","")',
        f'IF({blank("free_cash_flow")},"; no free cash flow (FCF yield)","")',
    ]
    return f"=MID({'&'.join(parts)},3,999)"


def export_company(con: duckdb.DuckDBPyConnection, company: Company, path: Path,
                   years: int = 10, prices_csv: Path | None = None,
                   missing: dict | None = None) -> Path:
    """Write the workbook. If `missing` is given, it receives {column: missing inputs}
    for each Valuation column with a blank input."""
    data = load_company(con, company.company_id, years)
    if not data.years:
        raise LookupError(f"No stored figures for {company.name}")
    prices = load_prices(prices_csv)
    unused = sorted(set(prices) - {str(fy) for fy in data.years} - {"latest"})
    if unused:
        log.warning("price file rows for %s ignored: the export covers %s-%s",
                    ", ".join(unused), data.years[0], data.years[-1])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    book = Book(path)
    book.year_cols = [xl_col_to_name(2 + j) for j in range(len(data.years))]

    # every statement row number must be known before any formula is written
    # Financial liabilities are shown only in years in which they are counted, so that
    # the components listed always add up to interest-bearing debt.
    for k, borrowings in FIN_LIABILITY_SIDES.items():
        by_year = data.values.get(k, {})
        for fy in [fy for fy in by_year if any(fy in data.values.get(b, {}) for b in borrowings)]:
            del by_year[fy]

    reported = [k for k in DEBT_COMPONENTS
                if any(fy in data.values.get(k, {}) for fy in data.years)]
    components = [(k, *COMPONENT_LABELS[k], "component") for k in reported]
    at = [row[0] for row in BALANCE_ROWS].index("interest_bearing_debt") + 1
    netted = [(k, *NET_DEBT_LABELS[k], "") for k in NET_DEBT_ITEMS
              if any(fy in data.values.get(k, {}) for fy in data.years)]
    balance_rows = BALANCE_ROWS[:at] + components + netted + [NET_DEBT_ROW] + BALANCE_ROWS[at:]
    for sheet, rows in ((INCOME, INCOME_ROWS), (BALANCE, balance_rows), (CASHFLOW, CASHFLOW_ROWS)):
        for i, (key, *_) in enumerate(rows):
            book.rows[sheet][key] = 5 + i
    _market_data(book, data, prices)  # its rows are needed by Valuation

    ccy = data.currency
    formulas = _statement_formulas(book, data)
    _statement(book, INCOME, INCOME_ROWS, data, formulas, f"{ccy} millions. Fiscal years in columns.")
    _statement(book, BALANCE, balance_rows, data, formulas,
               f"{ccy} millions. Fiscal years in columns. Interest-bearing debt is the sum of the "
               "components listed under it.")
    _statement(book, CASHFLOW, CASHFLOW_ROWS, data, formulas,
               f"{ccy} millions; outflows as positive numbers. Per-share figures in {ccy} and "
               "share counts as first reported in each year's own annual report.")

    def ctx(j: int, price_key: str | None = None) -> Ctx:
        price = f"'{MARKET}'!H{book.rows[MARKET][price_key]}" if price_key else None
        return Ctx(book, book.year_cols[j], book.year_cols[j - 1] if j else None,
                   book.year_cols, price)

    _ratio_sheet(book, RATIOS, RATIO_LIST, "Ratios / Tunnusluvut",
                 "Every value is a formula: click a cell to see the calculation. Kaikki arvot "
                 "ovat kaavoja: klikkaa solua nähdäksesi laskutavan. Definitions on the "
                 "Ratio definitions sheet / kaavat Ratio definitions -välilehdellä.",
                 data.years, [ctx(j) for j in range(len(data.years))])
    latest = prices.get("latest", {})
    latest_label = (f"Latest ({latest['retrieved'].isoformat()})" if latest.get("retrieved")
                    else "Latest")
    contexts = [ctx(j, str(fy)) for j, fy in enumerate(data.years)]
    contexts.append(ctx(len(data.years) - 1, "latest"))
    _ratio_sheet(book, VALUATION, VALUATION_LIST, "Valuation / Arvostus",
                 "Live formulas from the statements and the Market data sheet. Blank = an input "
                 "is missing, usually the share price. Latest = latest price with the latest "
                 "fiscal year's figures.",
                 [*data.years, latest_label], contexts)
    gap_row = max(book.rows[VALUATION].values()) + 2
    book.rows[VALUATION]["missing_inputs"] = gap_row
    book.put(VALUATION, gap_row, 1, "Missing inputs (why a value is blank)", bold=True,
             valign="top")
    book.put(VALUATION, gap_row, 2, "Puuttuvat lähtötiedot", italic=True, font_color=GREY,
             valign="top")
    keys = [str(fy) for fy in data.years] + ["latest"]
    fys = [*data.years, data.years[-1]]
    for j, (ctx_j, key, fy) in enumerate(zip(contexts, keys, fys)):
        book.put(VALUATION, gap_row, 3 + j, _missing_inputs(book, data, ctx_j, key, fy),
                 text_wrap=True, valign="top", font_size=8, font_color="#9C2A00")
    book.ws[VALUATION].set_row(gap_row - 1, 120)

    _definitions(book)
    _sources(book, data)
    _summary(book, company, data, latest_col=xl_col_to_name(2 + len(data.years)))
    book.ws[SUMMARY].activate()
    if missing is not None:
        headers = [*map(str, data.years), "latest"]
        for j, header in enumerate(headers):
            text = book.value(VALUATION, gap_row, 3 + j)
            if isinstance(text, str) and text:
                missing[header] = text
    errors = book.close()
    if errors:
        raise RuntimeError(f"formula errors in the workbook: {errors[:5]}")
    return path
