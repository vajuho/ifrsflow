"""Turn raw source payloads into canonical annual rows.

The rules are explained in docs/methodology.md. In short: only
annual reports, flows covering 350-380 days (52/53-week years in, quarters
bundled into 10-Ks out), balances only at year-ends of the same filing, and
every filing keeps its own figures, so restatements exist once per filing.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ifrsflow.models import RawFiling, SourceDataError
from ifrsflow.sources.esef import (
    MAX_ANNUAL_DAYS,
    MIN_ANNUAL_DAYS,
    annual_reports,
    filed_date,
    oim_date,
)

# item -> (statement, tags in priority order)
ITEMS: dict[str, tuple[str, list[str]]] = {
    "revenue": ("income", [
        "us-gaap:Revenues",
        "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
        "us-gaap:SalesRevenueNet",
        "us-gaap:SalesRevenueGoodsNet",
        "ifrs-full:Revenue",
        "ifrs-full:RevenueFromContractsWithCustomers",
    ]),
    "cost_of_revenue": ("income", [
        "us-gaap:CostOfRevenue",
        "us-gaap:CostOfGoodsAndServicesSold",
        "us-gaap:CostOfGoodsSold",
        "ifrs-full:CostOfSales",
    ]),
    "gross_profit": ("income", ["us-gaap:GrossProfit", "ifrs-full:GrossProfit"]),
    "operating_income": ("income", [
        "us-gaap:OperatingIncomeLoss",
        "ifrs-full:ProfitLossFromOperatingActivities",
    ]),
    "pretax_income": ("income", [
        "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        "ifrs-full:ProfitLossBeforeTax",
    ]),
    "income_tax": ("income", [
        "us-gaap:IncomeTaxExpenseBenefit",
        "ifrs-full:IncomeTaxExpenseContinuingOperations",
    ]),
    # attributable to owners of the parent; falls back to total profit when the
    # filer does not split out non-controlling interests (check source_tag)
    "net_income": ("income", [
        "us-gaap:NetIncomeLoss",
        "ifrs-full:ProfitLossAttributableToOwnersOfParent",
        "us-gaap:ProfitLoss",
        "ifrs-full:ProfitLoss",
    ]),
    "total_assets": ("balance", ["us-gaap:Assets", "ifrs-full:Assets"]),
    "current_assets": ("balance", [
        "us-gaap:AssetsCurrent",
        "ifrs-full:CurrentAssets",
        # excludes assets held for sale; some filers (e.g. Nokia from 2023) tag only this
        "ifrs-full:CurrentAssetsOtherThanAssetsOrDisposalGroupsClassifiedAsHeldForSaleOrAsHeldForDistributionToOwners",
    ]),
    "cash": ("balance", [
        "us-gaap:CashAndCashEquivalentsAtCarryingValue",
        "us-gaap:CashAndDueFromBanks",  # banks
        "us-gaap:CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "ifrs-full:CashAndCashEquivalents",
    ]),
    "total_liabilities": ("balance", ["us-gaap:Liabilities", "ifrs-full:Liabilities"]),
    "current_liabilities": ("balance", [
        "us-gaap:LiabilitiesCurrent",
        "ifrs-full:CurrentLiabilities",
        "ifrs-full:CurrentLiabilitiesOtherThanLiabilitiesIncludedInDisposalGroupsClassifiedAsHeldForSale",
    ]),
    # including non-controlling interests, so that A = L + E holds
    "total_equity": ("balance", [
        "us-gaap:StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "ifrs-full:Equity",
        "us-gaap:StockholdersEquity",
    ]),
    "equity_parent": ("balance", [
        "us-gaap:StockholdersEquity",
        "ifrs-full:EquityAttributableToOwnersOfParent",
    ]),
    "noncontrolling_interests": ("balance", [
        "us-gaap:MinorityInterest",
        "ifrs-full:NoncontrollingInterests",
    ]),
    # mezzanine equity, reported between liabilities and equity
    "temporary_equity": ("balance", [
        "us-gaap:TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
        "us-gaap:TemporaryEquityCarryingAmountAttributableToParent",
        "us-gaap:TemporaryEquityValueExcludingAdditionalPaidInCapital",
        "us-gaap:RedeemableNoncontrollingInterestEquityCarryingAmount",
    ]),
    "total_liabilities_and_equity": ("balance", [
        "us-gaap:LiabilitiesAndStockholdersEquity",
        "ifrs-full:EquityAndLiabilities",
    ]),
    "depreciation_amortization": ("income", [
        "us-gaap:DepreciationDepletionAndAmortization",
        "us-gaap:DepreciationAndAmortization",
        "us-gaap:DepreciationAmortizationAndAccretionNet",
        "ifrs-full:DepreciationAndAmortisationExpense",
        "ifrs-full:DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
        "ifrs-full:AdjustmentsForDepreciationAndAmortisationExpense",
        # named "depreciation", but Nokia uses it for depreciation and amortisation
        "ifrs-full:AdjustmentsForDepreciationExpense",
        # includes impairment losses (e.g. Novo Nordisk); visible in source_tag
        "ifrs-full:AdjustmentsForDepreciationAndAmortisationExpenseAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
    ]),
    "interest_expense": ("income", [
        "us-gaap:InterestExpense",
        "us-gaap:InterestExpenseNonoperating",
        "us-gaap:InterestExpenseDebt",
        "ifrs-full:InterestExpense",
        # all finance costs, which can include exchange and hedging losses
        "ifrs-full:FinanceCosts",
    ]),
    "inventories": ("balance", [
        "us-gaap:InventoryNet",
        "ifrs-full:Inventories",
        "ifrs-full:InventoriesTotal",
        "ifrs-full:Merchandise",  # H&M
    ]),
    # Debt. debt.py decides which of these count and whether they are the whole debt.
    "debt_noncurrent": ("balance", [
        "us-gaap:LongTermDebtNoncurrent",
        "us-gaap:LongTermDebtAndCapitalLeaseObligations",  # includes finance leases (KO)
        "ifrs-full:NoncurrentPortionOfNoncurrentBorrowings",
        "ifrs-full:LongtermBorrowings",
        "ifrs-full:NoncurrentBorrowings",
    ]),
    "debt_current": ("balance", [  # the current portion of long-term borrowings only
        "us-gaap:LongTermDebtCurrent",
        "us-gaap:LongTermDebtAndCapitalLeaseObligationsCurrent",
        "ifrs-full:CurrentPortionOfLongtermBorrowings",
    ]),
    "debt_current_total": ("balance", [
        "us-gaap:DebtCurrent",
        "ifrs-full:CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
        "ifrs-full:CurrentBorrowings",
    ]),
    "debt_total": ("balance", [
        "us-gaap:LongTermDebt",
        "us-gaap:LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        "ifrs-full:Borrowings",
    ]),
    "commercial_paper": ("balance", ["us-gaap:CommercialPaper"]),
    "other_short_term_borrowings": ("balance", ["us-gaap:OtherShortTermBorrowings"]),
    "short_term_borrowings": ("balance", [
        "us-gaap:ShortTermBorrowings",
        "ifrs-full:ShorttermBorrowings",
    ]),
    # borrowings by kind (H&M tags loans, OMV bonds and other borrowings, Volvo bonds)
    "loans_noncurrent": ("balance", [
        "ifrs-full:NoncurrentPortionOfNoncurrentLoansReceived",
        "ifrs-full:NoncurrentPortionOfNoncurrentSecuredBankLoansReceived",
        "ifrs-full:NoncurrentPortionOfNoncurrentUnsecuredBankLoansReceived",
    ]),
    "loans_current": ("balance", [
        "ifrs-full:CurrentLoansReceivedAndCurrentPortionOfNoncurrentLoansReceived",
        "ifrs-full:CurrentSecuredBankLoansReceivedAndCurrentPortionOfNoncurrentSecuredBankLoansReceived",
        "ifrs-full:CurrentUnsecuredBankLoansReceivedAndCurrentPortionOfNoncurrentUnsecuredBankLoansReceived",
    ]),
    "bonds_noncurrent": ("balance", [
        "ifrs-full:NoncurrentPortionOfNoncurrentBondsIssued",
        "ifrs-full:NoncurrentPortionOfNoncurrentNotesAndDebenturesIssued",
        "ifrs-full:NoncurrentDebtInstrumentsIssued",
    ]),
    "bonds_current": ("balance", [
        "ifrs-full:CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued",
        "ifrs-full:CurrentNotesAndDebenturesIssuedAndCurrentPortionOfNoncurrentNotesAndDebenturesIssued",
        "ifrs-full:CurrentDebtInstrumentsIssued",
    ]),
    "other_borrowings_noncurrent": ("balance", [
        "ifrs-full:NoncurrentPortionOfOtherNoncurrentBorrowings",
    ]),
    "other_borrowings_current": ("balance", [
        "ifrs-full:OtherCurrentBorrowingsAndCurrentPortionOfOtherNoncurrentBorrowings",
    ]),
    "lease_noncurrent": ("balance", ["ifrs-full:NoncurrentLeaseLiabilities"]),
    "lease_current": ("balance", ["ifrs-full:CurrentLeaseLiabilities"]),
    "lease_total": ("balance", ["ifrs-full:LeaseLiabilities"]),
    "finance_lease_noncurrent": ("balance", ["us-gaap:FinanceLeaseLiabilityNoncurrent"]),
    "finance_lease_current": ("balance", ["us-gaap:FinanceLeaseLiabilityCurrent"]),
    # Some filers (KONE, Kemira) tag their loans only as financial liabilities.
    "fin_liab_noncurrent": ("balance", [
        "ifrs-full:NoncurrentFinancialLiabilities",
        "ifrs-full:NoncurrentFinancialLiabilitiesAtAmortisedCost",
    ]),
    "fin_liab_current": ("balance", [
        "ifrs-full:CurrentFinancialLiabilities",
        "ifrs-full:CurrentFinancialLiabilitiesAtAmortisedCost",
    ]),
    "other_fin_liab_noncurrent": ("balance", ["ifrs-full:OtherNoncurrentFinancialLiabilities"]),
    "other_fin_liab_current": ("balance", ["ifrs-full:OtherCurrentFinancialLiabilities"]),
    # Net debt items, the way IFRS filers such as KONE net them in their own figures.
    # Only ifrs-full tags: US filers' own "net cash" figures differ too much to follow
    # (Apple counts long-term marketable securities), so their net debt is unchanged.
    # Current deposits, loan receivables and investments, subtracted from net debt.
    # KONE tags its "Deposits and loan receivables" line as other current financial
    # assets, Equinor its "current financial investments" as current financial assets
    # (derivatives and receivables on their own lines); those broader tags come last
    # (visible in source_tag).
    "deposits": ("balance", [
        "ifrs-full:ShorttermDepositsNotClassifiedAsCashEquivalents",
        "ifrs-full:CurrentInvestments",
        "ifrs-full:CurrentFinancialAssetsAtFairValueThroughProfitOrLoss",  # Novo Nordisk
        "ifrs-full:OtherCurrentFinancialAssets",
        "ifrs-full:CurrentFinancialAssets",
    ]),
    # see COMPANY_DEBT below: filled from borrowing tags that no item uses
    "debt_other_tags": ("balance", []),
    # Defined-benefit pension liabilities and assets; net debt adds the net deficit.
    "pension_liability": ("balance", [
        "ifrs-full:NoncurrentRecognisedLiabilitiesDefinedBenefitPlan",
        "ifrs-full:RecognisedLiabilitiesDefinedBenefitPlan",
    ]),
    "pension_asset": ("balance", [
        "ifrs-full:RecognisedAssetsDefinedBenefitPlan",
        "ifrs-full:NoncurrentRecognisedAssetsDefinedBenefitPlan",
    ]),
    "operating_cash_flow": ("cashflow", [
        "us-gaap:NetCashProvidedByUsedInOperatingActivities",
        "ifrs-full:CashFlowsFromUsedInOperatingActivities",
    ]),
    "capex": ("cashflow", [
        "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
        "us-gaap:PaymentsToAcquireProductiveAssets",
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        # includes intangibles and other non-current assets (e.g. Nokia)
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets",
    ]),
    "dividends_paid": ("cashflow", [
        "us-gaap:PaymentsOfDividends",
        "us-gaap:PaymentsOfDividendsCommonStock",
        "us-gaap:PaymentsOfOrdinaryDividends",
        "ifrs-full:DividendsPaidClassifiedAsFinancingActivities",
        "ifrs-full:DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities",
    ]),
    "share_buybacks": ("cashflow", [
        "us-gaap:PaymentsForRepurchaseOfCommonStock",
        "ifrs-full:PaymentsToAcquireOrRedeemEntitysShares",
    ]),
    "eps_diluted": ("pershare", [
        "us-gaap:EarningsPerShareDiluted",
        "us-gaap:EarningsPerShareBasicAndDiluted",
        "ifrs-full:DilutedEarningsPerShare",
        "ifrs-full:DilutedEarningsLossPerShare",  # the actual ifrs-full name
    ]),
    "eps_basic": ("pershare", [
        "us-gaap:EarningsPerShareBasic",
        "ifrs-full:BasicEarningsLossPerShare",
    ]),
    "dividends_per_share": ("pershare", [
        "us-gaap:CommonStockDividendsPerShareDeclared",
        "us-gaap:CommonStockDividendsPerShareCashPaid",
        "ifrs-full:DividendsRecognisedAsDistributionsToOwnersOfParentRelatingToCurrentYearPerShare",
        # proposed for the year just ended, the IFRS counterpart of "declared"
        "ifrs-full:DividendsProposedOrDeclaredBeforeFinancialStatementsAuthorisedForIssueButNotRecognisedAsDistributionToOwnersPerShare",
    ]),
    "shares_diluted_avg": ("pershare", [
        "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",
        "us-gaap:WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
        "ifrs-full:AdjustedWeightedAverageShares",
        "ifrs-full:WeightedAverageShares",  # basic
    ]),
    # Cover-page count after the year-end; stored at the filing's period end,
    # with the "as of" date appended to source_tag.
    "shares_outstanding": ("cover", [
        "dei:EntityCommonStockSharesOutstanding",
        "ifrs-full:NumberOfSharesOutstanding",
    ]),
}

# Debt tagged with something no item uses, usually a company's own extension concept
# (Neste's "NES:NonCurrentPortionOfNonCurrentBondsIssued...", Airbus's
# "airbus:LongtermFinancingLiabilities"). It is never counted, but debt.py needs to know
# that it exists. The largest such amount is stored; the tag is in source_tag.
COMPANY_DEBT = "debt_other_tags"
STANDARD_PREFIXES = ("ifrs-full:", "us-gaap:", "dei:", "srt:")
_DEBT_WORDS = re.compile(r"Borrowing|Loan|Debt|BondsIssued|LeaseLiabilit|InterestBearingLiabilit|"
                         r"InterestBearingCurrentLiabilit|(?:Longterm|LongTerm|Shortterm|ShortTerm|"
                         r"Current|Noncurrent)Financing")
_NOT_DEBT = re.compile(
    r"Receivable|Asset|Increase|Decrease|Change|Proceeds|Repayment|Payment|Expense|Income|Cost|"
    r"Interest(?!Bearing)|NonInterestBearing|NetDebt|Revaluation|Discount|Unamorti[sz]ed|Undrawn|"
    r"Held|LoansAndAdvances|DebtSecurities(?!.*(?:Issued|Borrowing))")


def is_company_specific(tag: str) -> bool:
    return ":" in tag and not tag.startswith(STANDARD_PREFIXES)


# For SEC filings, which tag the notes too, only the tags that can be balance sheet lines
# are looked at: most debt tags in the notes are fair values, limits or single loans.
US_DEBT_LINES = {f"us-gaap:{tag}" for tag in (
    "SeniorLongTermNotes", "SeniorNotes", "SeniorNotesCurrent", "SecuredDebt",
    "SecuredLongTermDebt", "SecuredDebtCurrent", "UnsecuredDebt", "UnsecuredLongTermDebt",
    "UnsecuredDebtCurrent", "ConvertibleDebt", "ConvertibleDebtNoncurrent",
    "ConvertibleDebtCurrent", "ConvertibleNotesPayable", "ConvertibleNotesPayableCurrent",
    "ConvertibleLongTermNotesPayable", "SubordinatedDebt", "SubordinatedLongTermDebt",
    "JuniorSubordinatedNotes", "NotesPayable", "NotesPayableCurrent", "LongTermNotesPayable",
    "LongTermNotesAndLoans", "NotesAndLoansPayable", "NotesAndLoansPayableCurrent",
    "LoansPayable", "LoansPayableCurrent", "LongTermLoansPayable", "LongTermLoansFromBank",
    "LongTermLineOfCredit", "LinesOfCreditCurrent", "LineOfCredit", "OtherLongTermDebt",
    "OtherLongTermDebtNoncurrent", "OtherLongTermDebtCurrent", "ShortTermBankLoansAndNotesPayable",
    "OtherLoansPayable", "OtherLoansPayableLongTerm", "DebtLongtermAndShorttermCombinedAmount",
)}


def is_other_debt_tag(tag: str) -> bool:
    """A borrowing-type tag that no item uses."""
    if ":" not in tag or tag.startswith("dei:") or TAG_TO_ITEMS.get(tag):
        return False
    if tag.startswith("us-gaap:"):
        return tag in US_DEBT_LINES
    local = tag.split(":", 1)[1]
    return bool(_DEBT_WORDS.search(local)) and not _NOT_DEBT.search(local)


def _items_for(tag: str) -> list[tuple[str, int]]:
    items = TAG_TO_ITEMS.get(tag)
    if items:
        return items
    return [(COMPANY_DEBT, 0)] if is_other_debt_tag(tag) else []


# (item, tag) pairs where the tag measures something else than the item and is used only
# for want of the item's own tag. A later filing that shows a period only under one of
# these must not replace the figure an earlier filing reported properly: Apple's 10-Ks
# show older year-end cash only including restricted cash, and Coca-Cola's show older
# equity only without non-controlling interests.
SUBSTITUTE_TAGS = (
    ("cash", "us-gaap:CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
    ("total_equity", "us-gaap:StockholdersEquity"),
)

# Unit kind per item; everything else is an amount of money.
UNIT_KINDS = {"eps_diluted": "per_share", "eps_basic": "per_share",
              "dividends_per_share": "per_share",
              "shares_diluted_avg": "shares", "shares_outstanding": "shares"}
FLOW_STATEMENTS = {"income", "cashflow", "pershare"}

# tag -> [(item, priority)]; one tag may feed several items (e.g. StockholdersEquity)
TAG_TO_ITEMS: dict[str, list[tuple[str, int]]] = defaultdict(list)
for _item, (_stmt, _tags) in ITEMS.items():
    for _prio, _tag in enumerate(_tags):
        TAG_TO_ITEMS[_tag].append((_item, _prio))

# 10-KT (a transition report when the fiscal year changes) covers less than a year
EDGAR_ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
EDGAR_TAXONOMIES = ("us-gaap", "ifrs-full", "dei")


def unit_kind(unit: str) -> str | None:
    """'USD' -> money, 'USD/shares' -> per_share, 'shares' -> shares."""
    if re.fullmatch(r"[A-Z]{3}", unit):
        return "money"
    if re.fullmatch(r"[A-Z]{3}/shares", unit):
        return "per_share"
    return "shares" if unit == "shares" else None


def _oim_unit(unit: str) -> str:
    """xBRL-JSON 'iso4217:EUR/xbrli:shares' -> 'EUR/shares', like EDGAR's units."""
    return "/".join(part.split(":")[-1] for part in unit.split("/"))


@dataclass(frozen=True)
class Fact:
    filing_id: str
    form: str
    filed_date: date
    tag: str
    start: date | None  # None for instants (balances)
    end: date  # inclusive
    value: float
    unit: str


def fiscal_year(period_end: date) -> int:
    """Calendar year the period ends in; 52/53-week years ending in the first
    week of January belong to the previous year."""
    if period_end.month == 1 and period_end.day <= 7:
        return period_end.year - 1
    return period_end.year


def edgar_facts(payload: dict) -> list[Fact]:
    out = []
    for taxonomy in EDGAR_TAXONOMIES:
        for tag, body in payload.get("facts", {}).get(taxonomy, {}).items():
            qtag = f"{taxonomy}:{tag}"
            if not _items_for(qtag):
                continue
            for unit, entries in body.get("units", {}).items():
                if unit_kind(unit) is None:
                    continue
                for e in entries:
                    if e.get("form") not in EDGAR_ANNUAL_FORMS or e.get("val") is None:
                        continue
                    out.append(Fact(
                        # a parent and its subsidiary can file one report together
                        filing_id=f"edgar:{payload['cik']}:{e['accn']}",
                        form=e["form"],
                        filed_date=date.fromisoformat(e["filed"]),
                        tag=qtag,
                        start=date.fromisoformat(e["start"]) if e.get("start") else None,
                        end=date.fromisoformat(e["end"]),
                        value=float(e["val"]),
                        unit=unit,
                    ))
    return out


_CORE_DIMENSIONS = {"concept", "entity", "period", "unit", "language"}


def xbrl_json_facts(payload: dict, filing_id: str, filed: date,
                    form: str = "ESEF") -> list[Fact]:
    """Facts from one xBRL-JSON report, skipping dimensional (breakdown) facts."""
    out = []
    for fact in payload.get("facts", {}).values():
        dims = fact.get("dimensions", {})
        if set(dims) - _CORE_DIMENSIONS:
            continue
        tag, value = dims.get("concept"), fact.get("value")
        unit = _oim_unit(dims.get("unit", ""))
        if not _items_for(tag or "") or unit_kind(unit) is None or value is None:
            continue
        period = dims["period"]
        if "/" in period:
            s, e = period.split("/")
            start, end = oim_date(s, is_end=False), oim_date(e, is_end=True)
        else:
            start, end = None, oim_date(period, is_end=True)
        out.append(Fact(filing_id, form, filed, tag, start, end, float(value), unit))
    return out


def annual_rows(facts: list[Fact], company_id: str, source: str) -> list[dict]:
    by_filing: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        by_filing[f.filing_id].append(f)

    rows = []
    for filing_id, ffacts in by_filing.items():
        flows = [f for f in ffacts if f.start is not None
                 and MIN_ANNUAL_DAYS <= (f.end - f.start).days <= MAX_ANNUAL_DAYS]
        cover = [f for f in ffacts if f.start is None and _is_cover(f.tag)]
        instants = [f for f in ffacts if f.start is None and not _is_cover(f.tag)]
        year_ends = {f.end for f in flows}
        if not year_ends and instants:  # balance-only filing
            year_ends = {max(f.end for f in instants)}
        kept = flows + [f for f in instants if f.end in year_ends]
        if not kept:
            continue

        money = [f.unit for f in kept if unit_kind(f.unit) == "money"]
        currency = Counter(money).most_common(1)[0][0] if money else None
        filing_period_end = max(year_ends)
        filed = min(f.filed_date for f in ffacts)
        form = ffacts[0].form

        # Per (period_end, item): lowest tag priority wins, then the filing's
        # main currency, then (cover page) the latest date, then the first fact.
        best: dict[tuple[date, str], tuple[tuple, Fact]] = {}
        for f in kept + cover:
            for item, prio in _items_for(f.tag):
                statement = ITEMS[item][0]
                # guards against a tag listed under the wrong statement or unit
                if unit_kind(f.unit) != UNIT_KINDS.get(item, "money"):
                    continue
                if statement == "cover":
                    key = (filing_period_end, item)
                    rank = (prio, False, -f.end.toordinal())
                else:
                    if (statement in FLOW_STATEMENTS) != (f.start is not None):
                        continue
                    key = (f.end, item)
                    rank = (prio, f.unit.split("/")[0] != currency, 0)
                    if item == COMPANY_DEBT:
                        rank = (prio, False, -abs(f.value))
                    elif item == "total_equity" and f.value == 0:
                        rank = (len(ITEMS[item][1]), False, 0)  # an empty total (KO 2007)
                if key not in best or rank < best[key][0]:
                    best[key] = (rank, f)

        for (period_end, item), (_, f) in sorted(best.items()):
            rows.append({
                "filing_id": filing_id,
                "company_id": company_id,
                "source": source,
                "form": form,
                "filed_date": filed,
                "filing_period_end": filing_period_end,
                "period_end": period_end,
                "fiscal_year": fiscal_year(period_end),
                "statement": ITEMS[item][0],
                "item": item,
                "value": f.value,
                "unit": f.unit,
                "source_tag": f"{f.tag}@{f.end}" if ITEMS[item][0] == "cover" else f.tag,
            })
    return rows


def _is_cover(tag: str) -> bool:
    return any(ITEMS[item][0] == "cover" for item, _ in _items_for(tag))


def normalize_edgar(payload: dict, company_id: str) -> list[dict]:
    return annual_rows(edgar_facts(payload), company_id, "edgar")


def normalize_esef(index: dict, folder: Path, company_id: str) -> list[dict]:
    facts: list[Fact] = []
    for year_end, attrs, payload in annual_reports(index, folder):
        found = xbrl_json_facts(payload, f"esef:{attrs['fxo_id']}",
                                date.fromisoformat(filed_date(attrs)))
        facts += [f for f in found if f.end <= year_end]  # a later date is a mistake
    return annual_rows(facts, company_id, "esef")


def normalize(raw: RawFiling) -> list[dict]:
    path = Path(raw.path)
    try:
        payload = json.loads(path.read_bytes())
    except ValueError:
        raise SourceDataError(f"{path} is damaged; run fetch again without --offline") from None
    if raw.source == "edgar":
        return normalize_edgar(payload, raw.company_id)
    if raw.source == "esef":
        return normalize_esef(payload, path.parent, raw.company_id)
    raise ValueError(f"Unknown source {raw.source!r}")


def detect_standard(rows: list[dict]) -> str | None:
    counts = Counter(r["source_tag"].split(":")[0] for r in rows
                     if r["source_tag"].startswith(("us-gaap:", "ifrs-full:")))
    if not counts:
        return None
    return "IFRS" if counts.most_common(1)[0][0] == "ifrs-full" else "US-GAAP"
