"""The ratios: their formulas, labels and explanations in English and Finnish."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ifrsflow.workbook import AMT, MULT, MULT1, PCT, PER_SHARE, RATIOS, VALUATION, Book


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
