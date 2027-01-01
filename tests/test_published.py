from __future__ import annotations

from datetime import date

import pytest
from conftest import edgar_fact

from ifrsflow.company_data import load_company
from ifrsflow.debt_facts import add_lease_room
from ifrsflow.facts import xbrl_json_facts
from ifrsflow.ltm import LTM, last_twelve_months
from ifrsflow.models import Company
from ifrsflow.normalize import annual_rows, normalize_edgar
from ifrsflow.storage import (
    init_db,
    note_update,
    replace_ltm,
    upsert_company,
    upsert_rows,
)
from ifrsflow.tags import SECURITIES

M = 1e6


# An EDGAR payload from {tag: [(value in millions, start, end, form, filed), ...]}
def us(tags, taxonomy="us-gaap", currency="USD"):
    facts = {}
    for tag, entries in tags.items():
        per_share = "PerShare" in tag
        unit = f"{currency}/shares" if per_share else "shares" if "Shares" in tag else currency
        facts[tag] = {"units": {unit: [
            edgar_fact(value if per_share else value * M, end, f"{form} {filed}", filed,
                       start=start, form=form) for value, start, end, form, filed in entries]}}
    return {"cik": 1, "entityName": "Test", "facts": {taxonomy: facts}}


def load(payload):
    con = init_db(":memory:")
    upsert_company(con, Company("cik:1", "Test", cik="1"))
    upsert_rows(con, normalize_edgar(payload, "cik:1"))
    replace_ltm(con, "cik:1", last_twelve_months(payload, "cik:1"))
    note_update(con, "cik:1", "reports", date(2026, 12, 29))
    return load_company(con, "cik:1", 10)


# One ESEF report from {tag: millions} at the year end
def load_esef(year, amounts):
    facts = {str(i): {"value": str(value * M), "dimensions": {
        "concept": f"ifrs-full:{tag}", "period": f"{year + 1}-01-01T00:00:00",
        "unit": "iso4217:EUR"}} for i, (tag, value) in enumerate(amounts.items())}
    found = add_lease_room(xbrl_json_facts({"facts": facts}, "esef:1", date(year + 1, 3, 1)))
    con = init_db(":memory:")
    upsert_company(con, Company("lei:1", "Test", lei="1"))
    upsert_rows(con, annual_rows(found, "lei:1", "esef"))
    return load_company(con, "lei:1", 10)


def debt(data, period):
    return sum(data.debt[period].components.values()) / M


# Published net debt 664.0: the balance sheet has no room for 114.0 of leases as well
def test_nokian_tyres_leases_are_inside_the_financial_liabilities():
    lines = {"Assets": 2313.8, "CashAndCashEquivalents": 146.9, "NoncurrentLeaseLiabilities": 73.7,
             "CurrentLeaseLiabilities": 40.3, "DeferredTaxLiabilities": 3.0,
             "NoncurrentFinancialLiabilities": 718.2, "OtherNoncurrentLiabilities": 4.6,
             "NoncurrentLiabilities": 725.9, "TradeAndOtherPayables": 324.4,
             "CurrentTaxLiabilities": 5.0, "CurrentProvisions": 1.6,
             "CurrentFinancialLiabilities": 92.7, "CurrentLiabilities": 423.7}
    data = load_esef(2025, lines)
    assert debt(data, 2025) - data.get("cash", 2025) == pytest.approx(664.0)
    assert any("already in the financial liabilities" in n for n in data.notes)
    lines |= {"NoncurrentLiabilities": 799.6, "CurrentLiabilities": 464.0}  # with their own lines
    assert debt(load_esef(2025, lines), 2025) == pytest.approx(924.9)


# A full year, the same months of that year and the months since then
def flows(year, last_months, months):
    k, q25, q26 = ("10-K", "2026-02-18"), ("10-Q", "2025-11-05"), ("10-Q", "2026-11-04")
    return [(year, "2025-01-01", "2025-12-31", *k), (last_months, "2025-01-01", "2025-09-30", *q25),
            (last_months, "2025-01-01", "2025-09-30", *q26), (months, "2026-01-01", "2026-09-30", *q26)]


FIGMA = {
    "NetIncomeLoss": flows(-1250.463, -1023.906, -335.901),
    "EarningsPerShareDiluted": flows(-3.71, -3.68, -0.64),
    "WeightedAverageNumberOfDilutedSharesOutstanding": [
        *flows(337.044, 278.409, 527.859), (532.417, "2026-07-01", "2026-09-30", "10-Q", "2026-11-04")],
    "RevenueFromContractWithCustomerExcludingAssessedTax": flows(1055.8, 752.0, 1094.9),
    "Assets": [(2348.2, None, "2025-12-31", "10-K", "2026-02-18"),
               (2490.7, None, "2026-09-30", "10-Q", "2026-11-04")],
}


# The four quarters published: −0.44, −0.27, −0.21 and −0.15. The share count almost doubled when
# the company was listed, so −3.71 + 3.68 − 0.64 = −0.67 would be wrong.
def test_figma_eps_of_the_last_twelve_months():
    data = load(us(FIGMA))
    assert data.get("eps_diluted", LTM) == pytest.approx(-1.07, abs=0.01)
    assert any("is net income / average shares" in n for n in data.notes)
    even = {"WeightedAverageNumberOfDilutedSharesOutstanding": flows(337.0, 337.0, 337.0),
            "EarningsPerShareDiluted": flows(-3.71, -3.04, -1.00)}
    data = load(us(FIGMA | even))
    assert data.get("eps_diluted", LTM) == pytest.approx(-3.71 + 3.04 - 1.00)


def balance(day, form, filed, **lines):
    return {tag: [(value, None, day, form, filed)] for tag, value in lines.items()}


def together(*parts):
    out = {}
    for tags in parts:
        for tag, entries in tags.items():
            out.setdefault(tag, []).extend(entries)
    return out


# As on the Balance sheet: debt less cash, current securities and deposits
def net_debt(data, period):
    assert period not in data.unknown_securities
    return debt(data, period) - data.get("cash", period) - sum(
        data.get(item, period) or 0 for item in SECURITIES)


# Published at the end of fiscal 2026: cash and marketable securities of 62,556, debt 8,468
def test_nvidia_securities_that_only_the_quarterly_reports_tag():
    income = {"NetIncomeLoss": [
        (120_067, "2025-01-27", "2026-01-25", "10-K", "2026-02-25"),
        (77_107, "2025-01-27", "2025-10-26", "10-Q", "2026-12-09"),
        (183_297, "2026-01-26", "2026-10-25", "10-Q", "2026-12-09")]}
    lines = {"AssetsCurrent": 125_605, "CashAndCashEquivalentsAtCarryingValue": 10_605,
             "AccountsReceivableNetCurrent": 38_466, "InventoryNet": 21_403,
             "PrepaidExpenseAndOtherAssetsCurrent": 3_180, "Assets": 206_803,
             "LongTermDebtNoncurrent": 7_469, "DebtCurrent": 999}
    before = balance("2025-01-26", "10-K", "2025-02-26", MarketableSecuritiesCurrent=34_621)
    annual = balance("2026-01-25", "10-K", "2026-02-25", **lines)
    interim = balance("2026-01-25", "10-Q", "2026-12-09", **lines, DebtSecuritiesCurrent=39_065,
                      EquitySecuritiesFvNi=12_886)
    newest = balance("2026-10-25", "10-Q", "2026-12-09", Assets=372_188)
    data = load(us(together(income, before, annual, interim, newest)))
    assert net_debt(data, 2026) == 8_468 - 62_556
    source = next(row for row in data.sources if row[2] == "marketable_shares")
    assert (source[0], source[7]) == (2026, "10-Q")
    # without the quarterly reports the amount is not known
    data = load(us(together(income, before, annual, newest)))
    assert data.unknown_securities == {2026: 51_951}


# Balance sheet of 2023: marketable securities 1,300. The 2,094 held for sale is in the notes.
def test_coca_cola_securities_next_to_assets_held_for_sale():
    lines = {"AssetsCurrent": 26_732, "CashAndCashEquivalentsAtCarryingValue": 9_366,
             "OtherShortTermInvestments": 2_997, "MarketableSecurities": 1_300,
             "AccountsReceivableNetCurrent": 3_410, "InventoryNet": 4_424,
             "PrepaidExpenseAndOtherAssetsCurrent": 5_235, "Assets": 97_703,
             "AssetsOfDisposalGroupIncludingDiscontinuedOperation": 2_094}
    data = load(us(balance("2023-12-31", "10-K", "2024-02-20", **lines)))
    assert data.get("securities_current", 2023) == 1_300
    assert data.get("other_short_term_investments", 2023) == 2_997


# Micron, 3 September 2026: short-term investments of 5,070. Figma uses the tag for a part.
def test_securities_tagged_as_available_for_sale():
    lines = {"Assets": 150_000, "AvailableForSaleSecuritiesDebtSecuritiesCurrent": 5_070}
    data = load(us(balance("2026-09-03", "10-K", "2026-10-01", **lines)))
    assert data.get("securities_current", 2026) == 5_070
    lines |= {"MarketableSecuritiesCurrent": 9_000}
    data = load(us(balance("2026-09-03", "10-K", "2026-10-01", **lines)))
    assert data.get("securities_current", 2026) == 9_000


# Marketable securities of 6,765, with a tag that does not say that they are current
def test_novo_nordisk_securities_of_2021():
    lines = {"CurrentAssets": 85_595, "CashAndCashEquivalents": 10_719, "Assets": 194_508,
             "CurrentDerivativeFinancialAssets": 1_690, "CurrentTaxAssetsCurrent": 1_119,
             "CurrentPrepaymentsAndOtherCurrentAssets": 5_037, "CurrentTradeReceivables": 40_643,
             "Inventories": 19_621, "FinancialAssetsAvailableforsale": 6_765}
    report = balance("2021-12-31", "20-F", "2022-02-02", **lines)
    assert load(us(report, "ifrs-full", "DKK")).get("deposits", 2021) == 6_765
    report = balance("2021-12-31", "20-F", "2022-02-02", **lines | {"CurrentAssets": 80_000})
    assert load(us(report, "ifrs-full", "DKK")).get("deposits", 2021) is None


# Of its equity of 65,193 at the end of 2025, 58,385 belongs to the common shares
def test_us_bancorp_preferred_stock():
    data = load(us(balance("2025-12-31", "10-K", "2026-02-20", Assets=692_345,
                           StockholdersEquity=65_193, PreferredStockValue=0,
                           PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount=6_808)))
    assert data.get("preferred_stock", 2025) == 6_808


def year(value, form="10-K", filed="2026-02-20", of=2025):
    return (value, f"{of}-01-01", f"{of}-12-31", form, filed)


# EBITDA needs both: 615 of depreciation and 238 of amortisation for 2025
def test_ge_vernova_depreciation_on_two_lines():
    flows = {tag: [year(full), (last, "2025-01-01", "2025-09-30", "10-Q", "2026-10-21"),
                   (now, "2026-01-01", "2026-09-30", "10-Q", "2026-10-21")]
             for tag, (full, last, now) in {
                 "NetIncomeLoss": (4_884, 1_216, 9_600), "Depreciation": (615, 446, 548),
                 "AmortizationOfIntangibleAssets": (238, 177, 650)}.items()}
    assets = {"Assets": [(60_000, None, "2025-12-31", "10-K", "2026-02-20"),
                         (70_000, None, "2026-09-30", "10-Q", "2026-10-21")]}
    data = load(us(flows | assets))
    assert data.get("depreciation_amortization", 2025) == 853
    assert data.get("depreciation_amortization", LTM) == 853 - 623 + 1_198
    assert any("which the company reports as separate lines" in n for n in data.notes)
    # Tesla has the amortisation in the notes of its annual reports only: not known to be the whole
    flows["AmortizationOfIntangibleAssets"] = [year(238)]
    data = load(us(flows | assets))
    assert data.get("depreciation_amortization", 2025) is None


# Depreciation 6,752 and amortisation 1,377 in the cash flow statement of 2017. The tag for the
# total has 177.
def test_intel_total_that_is_smaller_than_its_part():
    parts = {"Depreciation": 6_752, "AmortizationOfIntangibleAssets": 1_377}
    tags = {"Assets": [(123_249, None, "2017-12-30", "10-K", "2018-02-16")],
            "NetIncomeLoss": [(9_601, "2017-01-01", "2017-12-30", "10-K", "2018-02-16")],
            "DepreciationAndAmortization": [(177, "2017-01-01", "2017-12-30", "10-K", "2018-02-16")]}
    for tag, value in parts.items():
        tags[tag] = [(value, "2017-01-01", "2017-12-30", "10-K", "2018-02-16"),
                     (value * 0.7, "2017-01-01", "2017-09-30", "10-Q", "2017-10-26")]
    assert load(us(tags)).get("depreciation_amortization", 2017) == 8_129
    del tags["AmortizationOfIntangibleAssets"]
    assert load(us(tags)).get("depreciation_amortization", 2017) is None


# Four quarters of 0.62 or 0.63: 2.52 in the twelve months to September 2026
def test_bristol_myers_dividend_tagged_by_quarter():
    ends = ("03-31", "06-30", "09-30")
    starts = ("01-01", "04-01", "07-01")
    q = [(0.62 if y == 2025 else 0.63, f"{y}-{a}", f"{y}-{b}", "10-Q", f"{y}-10-30")
         for y in (2025, 2026) for a, b in zip(starts, ends)]
    months = [("2025-01-01", "2025-09-30", "10-Q", "2025-10-30"),
              ("2025-01-01", "2025-09-30", "10-Q", "2026-10-30"),
              ("2026-01-01", "2026-09-30", "10-Q", "2026-10-30")]
    net = {"NetIncomeLoss": [year(7_054), *((6_000, *m) for m in months)],
           "WeightedAverageNumberOfDilutedSharesOutstanding": [
               year(2_039), *((2_040, *m) for m in months)]}
    assets = {"Assets": [(90_000, None, "2025-12-31", "10-K", "2026-02-20"),
                         (92_000, None, "2026-09-30", "10-Q", "2026-10-30")]}
    dps = {"CommonStockDividendsPerShareDeclared": [year(2.49), *q]}
    assert load(us(net | assets | dps)).get("dividends_per_share", LTM) == pytest.approx(2.52)
    dps["CommonStockDividendsPerShareDeclared"].remove(q[0])
    assert load(us(net | assets | dps)).get("dividends_per_share", LTM) is None


# 1.64 in 2025, 0.41 in every quarter
@pytest.mark.parametrize("months, quarters, expected", [
    (0.41, (0.41, 0.41), 1.64),  # Bristol Myers 2019: one quarter tagged as the six months
    (0.82, (0.41, 0.41), 1.64),
    (None, (0.41, 0.82), None),  # JPMorgan 2019: the six months tagged as one quarter
])
def test_dividend_tagged_for_the_wrong_months(months, quarters, expected):
    halves = [(y, f"{y}-07-30") for y in (2025, 2026)]
    dps = [year(1.64)]
    for y, filed in halves:
        dps += [(quarters[0], f"{y}-01-01", f"{y}-03-31", "10-Q", filed),
                (quarters[1], f"{y}-04-01", f"{y}-06-30", "10-Q", filed)]
        if months:
            dps.append((months if y == 2026 else 0.82, f"{y}-01-01", f"{y}-06-30", "10-Q", filed))
    def flow(full_year, half):
        periods = [*halves, (2025, "2026-07-30")]
        return [year(full_year),
                *((half, f"{y}-01-01", f"{y}-06-30", "10-Q", filed) for y, filed in periods)]

    data = load(us({"NetIncomeLoss": flow(7_000, 3_500), "CommonStockDividendsPerShareDeclared": dps,
                    "WeightedAverageNumberOfDilutedSharesOutstanding": flow(2_000, 2_000),
                    "Assets": [(90_000, None, "2025-12-31", "10-K", "2026-02-20"),
                               (92_000, None, "2026-06-30", "10-Q", "2026-07-30")]}))
    assert data.get("net_income", LTM) == 7_000
    assert data.get("dividends_per_share", LTM) == (expected and pytest.approx(expected))


# Paid 4.61 a share for 2023 and 3.12 for 2024, but only the ordinary dividend is tagged: 2.11 and
# 2.52. Purchased commodities are the only cost tagged.
def test_conocophillips_dividend_and_cost():
    years = {2021: (1.75, 2_359, 1_328), 2022: (1.89, 5_726, 1_278), 2023: (2.11, 5_583, 1_206),
             2024: (2.52, 3_646, 1_181), 2025: (3.18, 3_995, 1_257)}
    tags = {tag: [year(values[i], of=y, filed=f"{y + 1}-02-15") for y, values in years.items()]
            for i, tag in enumerate(("CommonStockDividendsPerShareDeclared", "PaymentsOfDividends",
                                     "WeightedAverageNumberOfDilutedSharesOutstanding"))}
    tags |= {tag: [year(value, of=2025, filed="2026-02-15")] for tag, value in {
        "Revenues": 58_944, "CostOfGoodsAndServicesSold": 22_325, "ExplorationExpense": 407}.items()}
    data = load(us(tags))
    assert [data.get("dividends_per_share", y) for y in years] == [1.75, None, None, None, 3.18]
    assert "2023 (2.11 tagged, about 4.63 paid)" in "".join(data.notes)
    assert data.get("cost_of_revenue", 2025) is None
    assert any("Cost of revenue and gross profit are left blank for 2025" in n for n in data.notes)
    # a first dividend that is declared in one year and paid in the next (Micron)
    tags["CommonStockDividendsPerShareDeclared"] = [
        year(dps, of=y, filed=f"{y + 1}-02-15") for y, dps in ((2024, 0.10), (2025, 0.32))]
    tags["Revenues"].append(year(50_000, of=2024, filed="2025-02-15"))
    tags["PaymentsOfDividends"] = [year(0.42 * 1_181, of=2025, filed="2026-02-15")]
    assert load(us(tags)).get("dividends_per_share", 2025) == 0.32


# 513 million at the end of 2025, but only the year's average of 337 million is tagged
def test_figma_shares_at_the_end_of_2025():
    before = {"WeightedAverageNumberOfDilutedSharesOutstanding": [
        (195.6, "2024-01-01", "2024-12-31", "10-K", "2026-02-18")],
        "NetIncomeLoss": [(-732.1, "2024-01-01", "2024-12-31", "10-K", "2026-02-18")]}
    data = load(us(together(FIGMA, before)))
    assert data.shares_unclear == [2025]
    assert any("Shares for market cap are left blank for 2025" in n for n in data.notes)


@pytest.mark.parametrize("cover,tagged,average,used", [
    # Nokia: 5,742 million on the cover page include its own shares
    (5_742.2, {"NumberOfSharesOutstanding": 5_582.5}, 5_502.8, 5_582.5),
    # SAP: only the issued shares, of which about 1,166 million outstanding
    (1_228.5, {"NumberOfSharesIssued": 1_229}, 1_175, None),
    (1_228.5, {"NumberOfSharesIssued": 1_229}, 1_225, 1_228.5),
    # a count of something else
    (400, {"NumberOfSharesOutstanding": 40}, 401, 400)])
def test_a_companys_own_shares_are_not_outstanding(cover, tagged, average, used):
    k = ("2025-12-31", "20-F", "2026-03-01")
    tags = balance(*k, Assets=1_000, **tagged) | {
        "AdjustedWeightedAverageShares": [year(average, "20-F", "2026-03-01")],
        "ProfitLoss": [year(100, "20-F", "2026-03-01")]}
    data = us(tags, "ifrs-full", "EUR")
    data["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        edgar_fact(cover * M, k[0], f"20-F {k[2]}", k[2], form="20-F")]}}}
    data = load(data)
    assert data.get("shares_outstanding", 2025) == used
    assert any("the count on the report's cover page is of all issued shares" in n
               for n in data.notes) == (used is None)


# 4,510 million tagged for 2023 include its own shares; a year later it tagged 4,458
def test_novo_nordisk_share_count_and_dividend():
    def report(y, *tags):
        filed = f"{y + 1}-02-01"
        return together(*(
            {tag: [year(v, "20-F", filed, of)]} if tag in flow else
            {tag: [(v, None, f"{of}-12-31", "20-F", filed)]} for tag, v, of in tags))
    flow = ("ProfitLoss", "DividendsPaidOrdinarySharesPerShare", "AdjustedWeightedAverageShares")
    data = load(us(together(
        report(2023, ("ProfitLoss", 83_683, 2023), ("Assets", 314_486, 2023),
               ("AdjustedWeightedAverageShares", 4_494.8, 2023),
               ("NumberOfSharesOutstanding", 4_510, 2023),
               ("DividendsPaidOrdinarySharesPerShare", 9.4, 2023)),
        report(2024, ("ProfitLoss", 100_988, 2024), ("Assets", 465_630, 2024),
               ("AdjustedWeightedAverageShares", 4_463, 2024),
               ("NumberOfSharesOutstanding", 4_458, 2023),
               ("NumberOfSharesOutstanding", 4_441, 2024),
               ("DividendsPaidOrdinarySharesPerShare", 11.4, 2024))), "ifrs-full", "DKK"))
    assert [data.get("shares_outstanding", y) for y in (2023, 2024)] == [4_458, 4_441]
    assert [data.get("dividends_per_share", y) for y in (2023, 2024)] == [9.4, 11.4]


# The annual report tags short-term borrowings of 63, but the debt was 352
def test_ge_vernova_debt_without_its_long_term_part():
    net = {"NetIncomeLoss": [year(4_884), (1_216, "2025-01-01", "2025-09-30", "10-Q", "2025-10-22"),
                             (9_600, "2026-01-01", "2026-09-30", "10-Q", "2026-10-21")]}
    annual = balance("2025-12-31", "10-K", "2026-02-20", Assets=60_000, ShortTermBorrowings=63)
    newest = balance("2026-09-30", "10-Q", "2026-10-21", Assets=70_000,
                     LongTermDebtAndCapitalLeaseObligations=2_795,
                     LongTermDebtAndCapitalLeaseObligationsCurrent=31)
    data = load(us(together(net, annual, newest)))
    assert debt(data, LTM) == 2_826
    assert data.debt[2025].problem and data.get("short_term_borrowings", 2025) is None


def test_sampo_debt_has_a_true_reason():
    data = load_esef(2025, {"Assets": 25_723, "SubordinatedLiabilities": 1_317,
                            "InsuranceContractsIssuedThatAreLiabilities": 10_000})
    assert "ifrs-full:SubordinatedLiabilities" in data.debt[2025].problem
    assert data.financial
