from __future__ import annotations

import re

EDGAR_ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}  # a 10-KT is no full year
EDGAR_INTERIM_FORMS = {"10-Q", "10-Q/A", "6-K", "6-K/A"}

# Tags that the program looks at by name, and names of its own for calculated figures
BALANCE_SHEET_COUNT = "us-gaap:CommonStockSharesOutstanding"
UNUSED_COUNT = f"{BALANCE_SHEET_COUNT} (not used)"
COVER_COUNT = "dei:EntityCommonStockSharesOutstanding"
BASIC_COUNT = "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"
TRUST_COUNT = "shares on the cover page, with some that EPS leaves out"
ISSUED_COUNT = f"{COVER_COUNT} (issued shares, not used)"
ISSUED_TAG = "ifrs-full:NumberOfSharesIssued"
OUTSTANDING = "ifrs-full:NumberOfSharesOutstanding"
CORRECTED_COUNT = f"{OUTSTANDING} (as corrected in the next report)"
CAPEX_WITH_INTANGIBLES = (
    "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestment"
    "PropertyAndOtherNoncurrentAssets")
CAPEX = "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"
EXPLORATION_ASSETS = "ifrs-full:PurchaseOfExplorationAndEvaluationAssets"
CAPEX_WITH_EXPLORATION = f"{CAPEX} + PurchaseOfExplorationAndEvaluationAssets"
EXPLORATION = "us-gaap:ExplorationExpense"
PART_OF_COSTS = "cost of purchases only"
DEPRECIATION, AMORTIZATION = "us-gaap:Depreciation", "us-gaap:AmortizationOfIntangibleAssets"
AMORTIZATION_LINE = "us-gaap:AdjustmentForAmortization"  # of the cash flow statement
DEPRECIATION_PARTS = f"{DEPRECIATION} + AmortizationOfIntangibleAssets"
DEPRECIATION_LINES = f"{DEPRECIATION} + AdjustmentForAmortization"
# of the goods and services sold: all of it in some companies (MPLX), a part in others
SOLD_DEPRECIATION = "us-gaap:CostOfGoodsAndServicesSoldDepreciationAndAmortization"
ALL_DEPRECIATION = f"{SOLD_DEPRECIATION} (all there is)"
LEASE_AMORTIZATION = "us-gaap:OperatingLeaseRightOfUseAssetAmortizationExpense"
# IFRS companies with two lines and no total (UMC)
IFRS_DEPRECIATION = [("ifrs-full:DepreciationExpense", "ifrs-full:AmortisationExpense"),
                     ("ifrs-full:AdjustmentsForDepreciationExpense",
                      "ifrs-full:AdjustmentsForAmortisationExpense")]
# The company's own tags for depreciation and amortisation, and a standard one that has only the rest
OWN_DEPRECIATION = "depreciation or amortisation with the company's own tag"
DEPRECIATION_PART = "a part of depreciation and amortisation"
CASH = "us-gaap:CashAndCashEquivalentsAtCarryingValue"
RESTRICTED_CASH = "us-gaap:CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
CASH_LESS_RESTRICTED = f"{RESTRICTED_CASH} − restricted cash"
CUSTOMERS_CASH = f"{RESTRICTED_CASH} (mostly customers' money)"
# Restricted cash is tagged in one of these ways, on one line or as current and non-current
RESTRICTED_LINES = [[f"us-gaap:{tag}" for tag in tags] for tags in (
    ("RestrictedCashCurrent", "RestrictedCashNoncurrent"),
    ("RestrictedCashAndCashEquivalentsAtCarryingValue", "RestrictedCashAndCashEquivalentsNoncurrent"),
    ("RestrictedCash",), ("RestrictedCashAndCashEquivalents",))]
BANK_CASH = "us-gaap:CashAndDueFromBanks"
CASH_EQUIVALENTS = "us-gaap:CashEquivalentsAtCarryingValue"
CUSTOMER_DEPOSITS = "us-gaap:Deposits"
# of the bonds a company has bought back or converted, and of its associates (Bloom Energy)
OTHER_LOSSES = "losses on debt and associates"
LOSS_TAGS = {"us-gaap:GainsLossesOnExtinguishmentOfDebt": -1,
             "us-gaap:InducedConversionOfConvertibleDebtExpense": 1,
             "us-gaap:IncomeLossFromEquityMethodInvestments": -1}
MARKETABLE_SECURITIES = "us-gaap:MarketableSecurities"
MARKETABLE_SHARES = "us-gaap:EquitySecuritiesFvNi"
AVAILABLE_FOR_SALE = "ifrs-full:FinancialAssetsAvailableforsale"
LINE_OF_DEPOSITS = "ifrs-full:ShorttermDepositsClassifiedAsCashEquivalents"
ALL_FINANCIAL_ASSETS = "ifrs-full:CurrentFinancialAssets, sum of its kinds"
UNKNOWN_SECURITIES = "current assets without a line of their own"
LEASE_ROOM = "liabilities without a line of their own,"
FINANCE_LEASES = "us-gaap:FinanceLeaseLiability"
DEBT_PRINCIPAL = "us-gaap:DebtInstrumentCarryingAmount"
DEBT_DRAWN = "short-term debt drawn less repaid"
NOT_IN_DEBT = "(not in the debt tags)"
IN_BORROWINGS = "(in the borrowings)"
MAYBE_IN_DEBT = "(may be in the borrowings)"
WITHOUT_CURRENT = "us-gaap:LongTermDebt (without the current portion)"
LARGER_TOTAL = "(larger than the debt tags)"
ONLY_DEBT = "(the only debt)"
FOUR_QUARTERS = "(sum of four quarters)"
CORRECTED_UNIT = "(unit corrected)"  # tagged in pence or cents, or a thousand times too large
UNFIT_EPS = "diluted EPS (does not fit net income)"
# the same as EPS if no business has been sold, see pershare.check_per_share (WEC)
CONTINUING_EPS = "us-gaap:IncomeLossFromContinuingOperationsPerDilutedShare"
NET_BANK_INCOME = ["us-gaap:InterestIncomeExpenseNet", "us-gaap:NoninterestIncome"]
BANK_REVENUE = "us-gaap:InterestIncomeExpenseNet + NoninterestIncome"
FINANCING_LIABILITIES = "ifrs-full:LiabilitiesArisingFromFinancingActivities"  # with leases
PAID_TO_OWNERS = "ifrs-full:DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities"
PAID_TO_ALL = "ifrs-full:DividendsPaidClassifiedAsFinancingActivities"
PAID_IN_YEAR = "ifrs-full:DividendsRecognisedAsDistributionsToOwnersPerShare"
MINORITY_PROFIT = "us-gaap:NetIncomeLossAttributableToNoncontrollingInterest"
OWNERS_PROFIT = "us-gaap:ProfitLoss − NetIncomeLossAttributableToNoncontrollingInterest"
COMMON_PROFIT = "us-gaap:NetIncomeLossAvailableToCommonStockholdersBasic"
PARTIAL_CAPEX = ["us-gaap:PaymentsForCapitalImprovements",
                 "us-gaap:PaymentsToAcquireOtherProductiveAssets"]
KINDS_OF_REVENUE = [f"ifrs-full:RevenueFrom{kind}" for kind in (
    "SaleOfGoods", "RenderingOfTelecommunicationServices", "RenderingOfServices")]

# all debt with its current portion, but in some companies without short-term borrowings
TOTAL_DEBT = ["us-gaap:DebtAndCapitalLeaseObligations",
              "us-gaap:DebtLongtermAndShorttermCombinedAmount"]


def _with_corrected(tags: list[str]) -> list[str]:
    return [name for tag in tags for name in (tag, f"{tag} {CORRECTED_UNIT}")]


# item -> (statement, tags in priority order)
ITEMS: dict[str, tuple[str, list[str]]] = {
    "revenue": ("income", [
        "us-gaap:Revenues",
        BANK_REVENUE,  # M&T Bank, whose next tag has the fees only
        "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
        "us-gaap:SalesRevenueNet",
        "us-gaap:SalesRevenueGoodsNet",
        "ifrs-full:Revenue",
        "ifrs-full:RevenueFromContractsWithCustomers",
        *KINDS_OF_REVENUE,  # Novartis, Sanofi and Telefônica Brasil, see facts.check_revenue
    ]),
    "cost_of_revenue": ("income", [
        "us-gaap:CostOfRevenue",
        "us-gaap:CostOfGoodsAndServicesSold",
        "us-gaap:CostOfGoodsSold",
        "ifrs-full:CostOfSales",
    ]),
    "cost_unused": ("income", [PART_OF_COSTS]),  # only for a note
    "gross_profit": ("income", ["us-gaap:GrossProfit", "ifrs-full:GrossProfit"]),
    "operating_income": ("income", [
        "us-gaap:OperatingIncomeLoss",
        "ifrs-full:ProfitLossFromOperatingActivities",
    ]),
    # these show if the operating income can be right, see company_data._check_operating_income
    "other_income": ("income", ["us-gaap:OtherNonoperatingIncomeExpense"]),
    "nonoperating_income": ("income", ["us-gaap:NonoperatingIncomeExpense"]),
    "other_losses": ("income", [OTHER_LOSSES]),
    "discontinued_income": ("income", [
        "us-gaap:IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity",
        "us-gaap:IncomeLossFromDiscontinuedOperationsNetOfTax",
        "ifrs-full:ProfitLossFromDiscontinuedOperations",
    ]),
    "preferred_dividends": ("income", [
        "us-gaap:PaymentsOfDividendsPreferredStockAndPreferenceStock",
        "us-gaap:DividendsPreferredStockCash",
        "us-gaap:DividendsPreferredStock",
        "us-gaap:PreferredStockDividendsIncomeStatementImpact",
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
    # the owners' share, or the whole profit if non-controlling interests are not shown apart
    "net_income": ("income", [
        "us-gaap:NetIncomeLoss",
        "ifrs-full:ProfitLossAttributableToOwnersOfParent",
        OWNERS_PROFIT,
        COMMON_PROFIT,  # Booking
        "us-gaap:ProfitLoss",
        "ifrs-full:ProfitLoss",
    ]),
    "total_assets": ("balance", ["us-gaap:Assets", "ifrs-full:Assets"]),
    "current_assets": ("balance", [
        "us-gaap:AssetsCurrent",
        "ifrs-full:CurrentAssets",
        # without assets held for sale: the only one Nokia tags since 2023
        "ifrs-full:CurrentAssetsOtherThanAssetsOrDisposalGroupsClassifiedAsHeldForSaleOrAsHeldForDistributionToOwners",
    ]),
    "cash": ("balance", [
        "us-gaap:CashAndCashEquivalentsAtCarryingValue",
        "us-gaap:CashAndDueFromBanks",  # banks
        CASH_LESS_RESTRICTED,
        RESTRICTED_CASH,
        "us-gaap:Cash",
        "ifrs-full:CashAndCashEquivalents",
    ]),
    "cash_unused": ("balance", [CUSTOMERS_CASH]),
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
        "us-gaap:PartnersCapitalIncludingPortionAttributableToNoncontrollingInterest",
        "us-gaap:StockholdersEquity",
    ]),
    "equity_parent": ("balance", [
        "us-gaap:StockholdersEquity",
        "us-gaap:PartnersCapital",
        "ifrs-full:EquityAttributableToOwnersOfParent",
    ]),
    # part of StockholdersEquity, but not of the common shares' value
    "preferred_stock": ("balance", [
        # with the paid-in capital first: the value alone can be the par value (U.S. Bancorp)
        "us-gaap:PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount",
        "us-gaap:PreferredStockIncludingAdditionalPaidInCapital",
        "us-gaap:PreferredStockValue",
        "us-gaap:PreferredStockValueOutstanding",
        "us-gaap:ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue",  # Alphabet
    ]),
    # used if the preferred stock itself is tagged at its par value (American Homes 4 Rent)
    "preferred_liquidation": ("balance", ["us-gaap:PreferredStockLiquidationPreferenceValue"]),
    "noncontrolling_interests": ("balance", [
        "us-gaap:MinorityInterest",
        "us-gaap:OtherMinorityInterests",  # WEC
        "ifrs-full:NoncontrollingInterests",
    ]),
    # "mezzanine" equity, reported between liabilities and equity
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
        # first, because it is a cash flow statement line: Apple used the next two until 2017
        # in its notes, for property and equipment only
        "us-gaap:DepreciationAmortizationAndAccretionNet",
        "us-gaap:DepreciationDepletionAndAmortization",
        # us-gaap:Depreciation is not used alone: it is without amortisation (Alphabet)
        "us-gaap:DepreciationAndAmortization",
        DEPRECIATION_LINES,
        DEPRECIATION_PARTS,
        ALL_DEPRECIATION,
        "ifrs-full:DepreciationAndAmortisationExpense",
        # before the next one, which can be a small part of it in the notes (Rio Tinto)
        "ifrs-full:AdjustmentsForDepreciationAndAmortisationExpense",
        *(f"{first} + {second.removeprefix('ifrs-full:')}" for first, second in IFRS_DEPRECIATION),
        "ifrs-full:DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
        # named "depreciation", but Nokia uses it for depreciation and amortisation
        "ifrs-full:AdjustmentsForDepreciationExpense",
        # with impairment losses (Novo Nordisk), which gets a note
        "ifrs-full:AdjustmentsForDepreciationAndAmortisationExpenseAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
    ]),
    "depreciation_part": ("income", [DEPRECIATION_PART]),  # only for a note
    "interest_expense": ("income", [
        "us-gaap:InterestExpense",
        "us-gaap:InterestExpenseNonoperating",
        "us-gaap:InterestExpenseDebt",
        "ifrs-full:InterestExpense",
        # all finance costs, which can include exchange and hedging losses
        "ifrs-full:FinanceCosts",
    ]),
    # Current securities of US companies, which net debt counts as cash. Without
    # AvailableForSaleSecuritiesDebtSecurities, which has cash equivalents and long-term ones too.
    "securities_current": ("balance", [
        "us-gaap:MarketableSecuritiesCurrent",
        "us-gaap:AvailableForSaleSecuritiesCurrent",  # the same line until 2018 (Apple)
        "us-gaap:ShortTermInvestments",
        "us-gaap:DebtSecuritiesCurrent",  # without shares, which are then the next item (NVIDIA)
        "us-gaap:DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent",  # Nike
        # Micron; other companies use it in the notes for a part of the lines above
        "us-gaap:AvailableForSaleSecuritiesDebtSecuritiesCurrent",
        MARKETABLE_SECURITIES,  # Coca-Cola; may include long-term ones
    ]),
    "marketable_shares": ("balance", [MARKETABLE_SHARES]),
    "other_short_term_investments": ("balance", ["us-gaap:OtherShortTermInvestments",
                                                 LINE_OF_DEPOSITS]),  # CD Projekt
    # calculated in facts.check_securities: there may be securities, but it is not known how much
    "securities_unknown": ("balance", [UNKNOWN_SECURITIES]),
    # deposits of customers and insurance liabilities show that a company is a bank or an insurer
    "financial_business": ("balance", [
        "us-gaap:Deposits",
        "us-gaap:LiabilityForFuturePolicyBenefits",
        "us-gaap:LiabilityForClaimsAndClaimsAdjustmentExpense",
        "us-gaap:LiabilityForFuturePolicyBenefitsAndUnpaidClaimsAndClaimsAdjustmentExpense",
        "ifrs-full:DepositsFromCustomers",
        "ifrs-full:InsuranceContractsIssuedThatAreLiabilities",
        "ifrs-full:LiabilitiesUnderInsuranceContractsAndReinsuranceContractsIssued",
    ]),
    # and these that it is a broker, if they are a large part of the balance sheet
    "customer_payables": ("balance", ["srt:PayablesToCustomers", "us-gaap:PayablesToCustomers"]),
    "inventories": ("balance", [
        "us-gaap:InventoryNet",
        "us-gaap:InventoryFinishedGoodsNetOfReserves",  # Nike
        "us-gaap:PublicUtilitiesInventory",
        "us-gaap:EnergyRelatedInventory",  # WEC
        "ifrs-full:Inventories",
        "ifrs-full:InventoriesTotal",
        "ifrs-full:Merchandise",  # H&M
    ]),
    # debt.py decides which of the debt items count, and whether they are the whole debt
    "debt_noncurrent": ("balance", [
        "us-gaap:LongTermDebtNoncurrent",
        WITHOUT_CURRENT,  # Tesla, see debt_facts.check_debt
        f"us-gaap:ConvertibleDebtNoncurrent {ONLY_DEBT}",
        f"us-gaap:ConvertibleLongTermNotesPayable {ONLY_DEBT}",  # DoorDash
        "us-gaap:LongTermDebtAndCapitalLeaseObligations",  # with finance leases (Coca-Cola)
        "ifrs-full:NoncurrentPortionOfNoncurrentBorrowings",
        "ifrs-full:LongtermBorrowings",
        "ifrs-full:NoncurrentBorrowings",
    ]),
    "debt_current": ("balance", [  # the current portion of long-term borrowings only
        "us-gaap:LongTermDebtCurrent",
        f"us-gaap:ConvertibleDebtCurrent {ONLY_DEBT}",
        f"us-gaap:ConvertibleNotesPayableCurrent {ONLY_DEBT}",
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
        *(f"{tag} {LARGER_TOTAL}" for tag in TOTAL_DEBT),
        "ifrs-full:Borrowings",
    ]),
    # the IFRS tags of the next two only if facts show that they are outside the borrowings (Novartis)
    "commercial_paper": ("balance", ["us-gaap:CommercialPaper",
                                     f"ifrs-full:CommercialPapersIssued {NOT_IN_DEBT}"]),
    "other_short_term_borrowings": ("balance", ["us-gaap:OtherShortTermBorrowings",
                                                f"ifrs-full:ShorttermBorrowings {NOT_IN_DEBT}"]),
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
    # of US companies the finance leases only, see debt_facts.check_finance_leases
    "lease_noncurrent": ("balance", ["ifrs-full:NoncurrentLeaseLiabilities",
                                     f"ifrs-full:NoncurrentLeaseLiabilities {MAYBE_IN_DEBT}",
                                     f"{FINANCE_LEASES}Noncurrent {NOT_IN_DEBT}"]),
    "lease_current": ("balance", ["ifrs-full:CurrentLeaseLiabilities",
                                  f"ifrs-full:CurrentLeaseLiabilities {MAYBE_IN_DEBT}",
                                  f"{FINANCE_LEASES}Current {NOT_IN_DEBT}"]),
    "lease_total": ("balance", ["ifrs-full:LeaseLiabilities",
                                f"ifrs-full:LeaseLiabilities {MAYBE_IN_DEBT}",
                                f"{FINANCE_LEASES} {NOT_IN_DEBT}"]),
    "lease_inside": ("balance", [f"ifrs-full:{tag} {IN_BORROWINGS}" for tag in (
        "LeaseLiabilities", "NoncurrentLeaseLiabilities", "CurrentLeaseLiabilities")]),
    # the amount to be repaid, for a check
    "debt_principal": ("balance", [DEBT_PRINCIPAL]),
    # short-term loans drawn in the months, although no such debt is tagged (Robinhood)
    "debt_drawn": ("balance", [DEBT_DRAWN]),
    "net_debt_tagged": ("balance", ["ifrs-full:NetDebt"]),  # the company's own figure, for a check
    # calculated in debt_facts.add_lease_room: what the other lines leave of the liabilities
    "lease_room_noncurrent": ("balance", [f"{LEASE_ROOM} noncurrent"]),
    "lease_room_current": ("balance", [f"{LEASE_ROOM} current"]),
    "finance_lease_noncurrent": ("balance", [f"{FINANCE_LEASES}Noncurrent"]),
    "finance_lease_current": ("balance", [f"{FINANCE_LEASES}Current"]),
    "finance_lease_total": ("balance", [FINANCE_LEASES]),
    # KONE and Kemira tag their loans only as financial liabilities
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
    # Current deposits, loan receivables and investments of IFRS companies, which net debt counts as
    # cash, as KONE, Kesko, Nokia, Equinor and Novo Nordisk do in their own figures. The broader
    # tags come last: KONE has its deposits and loan receivables under OtherCurrentFinancialAssets,
    # and Equinor its financial investments under CurrentFinancialAssets.
    "deposits": ("balance", [
        ALL_FINANCIAL_ASSETS,  # TSMC, see facts.add_financial_assets
        "ifrs-full:ShorttermDepositsNotClassifiedAsCashEquivalents",
        "ifrs-full:CurrentInvestments",
        "ifrs-full:CurrentFinancialAssetsAtFairValueThroughProfitOrLoss",  # Novo Nordisk
        "ifrs-full:OtherCurrentFinancialAssets",
        "ifrs-full:CurrentFinancialAssets",
        AVAILABLE_FOR_SALE,  # Novo Nordisk 2021; may include long-term ones
    ]),
    "debt_other_tags": ("balance", []),  # see COMPANY_DEBT
    # defined-benefit pensions, whose deficit is a part of the adjusted net debt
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
        "us-gaap:NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        "ifrs-full:CashFlowsFromUsedInOperatingActivitiesContinuingOperations",
    ]),
    "capex": ("cashflow", [
        "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
        "us-gaap:PaymentsToAcquireProductiveAssets",
        "us-gaap:PaymentsToAcquireOtherPropertyPlantAndEquipment",  # Eli Lilly's only line
        "us-gaap:PaymentsForProceedsFromProductiveAssets",  # less what was sold (M&T Bank)
        *PARTIAL_CAPEX,  # see facts.check_partial_capex
        CAPEX_WITH_EXPLORATION,  # Ecopetrol
        CAPEX,
        CAPEX_WITH_INTANGIBLES,  # Nokia
    ]),
    # only for a note, if the capital expenditure is without them
    "intangibles_bought": ("cashflow", [
        "ifrs-full:PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"]),
    "development_costs": ("cashflow", [
        "ifrs-full:PaymentsForDevelopmentProjectExpenditure"]),
    "dividends_paid": ("cashflow", [
        "us-gaap:PaymentsOfDividends",
        "us-gaap:PaymentsOfDividendsCommonStock",
        "us-gaap:PaymentsOfOrdinaryDividends",
        PAID_TO_OWNERS,
        PAID_TO_ALL,  # also to minority owners
    ]),
    "share_buybacks": ("cashflow", [
        "us-gaap:PaymentsForRepurchaseOfCommonStock",
        "ifrs-full:PaymentsToAcquireOrRedeemEntitysShares",
    ]),
    "eps_diluted": ("pershare", _with_corrected([
        "us-gaap:EarningsPerShareDiluted",
        "us-gaap:EarningsPerShareBasicAndDiluted",
        "ifrs-full:DilutedEarningsPerShare",
        "ifrs-full:DilutedEarningsLossPerShare",
        "ifrs-full:DilutedEarningsLossPerShareFromContinuingOperations",
        "ifrs-full:BasicAndDilutedEarningsLossPerShare",  # Marimekko has one line for both
        "ifrs-full:BasicAndDilutedEarningsLossPerShareFromContinuingOperations",
        "us-gaap:NetIncomeLossNetOfTaxPerOutstandingLimitedPartnershipUnitDiluted",
        CONTINUING_EPS,
    ])),
    "eps_basic": ("pershare", _with_corrected([
        "us-gaap:EarningsPerShareBasic",
        "ifrs-full:BasicEarningsLossPerShare",
        "ifrs-full:BasicAndDilutedEarningsLossPerShare",
        "us-gaap:NetIncomeLossPerOutstandingLimitedPartnershipUnitBasicNetOfTax",
    ])),
    "eps_unfit": ("pershare", [UNFIT_EPS]),  # only for a note
    "dividends_per_share": ("pershare", _with_corrected([
        "us-gaap:CommonStockDividendsPerShareDeclared",
        "us-gaap:CommonStockDividendsPerShareCashPaid",
        "us-gaap:DistributionMadeToLimitedPartnerDistributionsDeclaredPerUnit",
        *(f"us-gaap:{tag} {FOUR_QUARTERS}" for tag in (
            "CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid",
            "DistributionMadeToLimitedPartnerDistributionsDeclaredPerUnit")),
        "ifrs-full:DividendsRecognisedAsDistributionsToOwnersOfParentRelatingToCurrentYearPerShare",
        # proposed for the year just ended, the IFRS counterpart of "declared"
        "ifrs-full:DividendsProposedOrDeclaredBeforeFinancialStatementsAuthorisedForIssueButNotRecognisedAsDistributionToOwnersPerShare",
        "ifrs-full:DividendsPaidOrdinarySharesPerShare",  # Novo Nordisk: total for the year
        PAID_IN_YEAR,  # BAT
    ])),
    # used if the one before is the final dividend only, see company_data._check_final_dividend
    "dividend_in_year": ("pershare", _with_corrected([PAID_IN_YEAR])),
    "shares_diluted_avg": ("pershare", [
        "us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding",
        "us-gaap:WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
        "us-gaap:WeightedAverageLimitedPartnershipUnitsOutstandingDiluted",
        "ifrs-full:AdjustedWeightedAverageShares",
        "ifrs-full:WeightedAverageShares",  # basic
    ]),
    # Usually the cover page's count, from after the year end. It is stored for the year end, with its
    # own date at the end of source_tag.
    "shares_outstanding": ("cover", [
        # first, because the cover page of foreign companies can have all issued shares, also
        # those the company has bought back (Nokia)
        CORRECTED_COUNT,
        OUTSTANDING,
        COVER_COUNT,
        # for companies whose cover page has one count per share class (Alphabet), which the SEC's
        # data leaves out
        BALANCE_SHEET_COUNT,
    ]),
    # a count that does not fit, stored only for a note
    "shares_unused": ("cover", [UNUSED_COUNT, ISSUED_COUNT, TRUST_COUNT]),
}

# Debt under a tag that no item uses, usually the company's own, such as Airbus's
# airbus:LongtermFinancingLiabilities. It is never counted, but debt.py needs to know that it exists.
# The largest such amount is stored.
COMPANY_DEBT = "debt_other_tags"
# Items for the program itself, not figures of the company
HELPER_ITEMS = (COMPANY_DEBT, "lease_room_noncurrent", "lease_room_current",
                "securities_unknown", "cost_unused", "cash_unused", "financial_business",
                "customer_payables", "dividend_in_year",
                "other_income", "nonoperating_income", "other_losses", "net_debt_tagged",
                "discontinued_income", "preferred_dividends", "preferred_liquidation",
                "debt_principal", "debt_drawn", "lease_inside", "eps_unfit",
                "intangibles_bought", "development_costs", "depreciation_part")

# The other items are amounts of money
UNIT_KINDS = {"eps_diluted": "per_share", "eps_basic": "per_share", "eps_unfit": "per_share",
              "dividends_per_share": "per_share", "dividend_in_year": "per_share",
              "shares_diluted_avg": "shares", "shares_outstanding": "shares",
              "shares_unused": "shares"}
FLOW_STATEMENTS = {"income", "cashflow", "pershare"}

# tag -> [(item, priority)]. StockholdersEquity belongs to two items.
TAG_TO_ITEMS: dict[str, list[tuple[str, int]]] = {}
for _item, (_, _tags) in ITEMS.items():
    for _priority, _tag in enumerate(_tags):
        TAG_TO_ITEMS.setdefault(_tag, []).append((_item, _priority))

# Tags used only when the item's own tag is missing, as they measure something else. They must not
# replace the proper figure of an earlier filing: Apple's reports show the cash of older years only
# with restricted cash, and Coca-Cola's the equity only without non-controlling interests.
SUBSTITUTE_TAGS = (
    ("cash", CASH_LESS_RESTRICTED),
    ("cash", RESTRICTED_CASH),
    ("cash", "us-gaap:Cash"),
    ("total_equity", "us-gaap:StockholdersEquity"),
)

# In SEC filings only the debt tags that can be balance sheet lines are looked at: most of those in
# the notes are fair values, limits or single loans.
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
_DEBT_WORDS = re.compile(
    r"Borrowing|Loan|Debt|BondsIssued|SubordinatedLiabilit|LeaseLiabilit|InterestBearingLiabilit|"
    r"InterestBearingCurrentLiabilit|"
    r"(?:Longterm|LongTerm|Shortterm|ShortTerm|Current|Noncurrent)Financing")
_NOT_DEBT = re.compile(
    r"Receivable|Asset|Increase|Decrease|Change|Proceeds|Repayment|Payment|Expense|Income|Cost|"
    r"Interest(?!Bearing)|NonInterestBearing|NetDebt|Revaluation|Discount|Unamorti[sz]ed|Undrawn|"
    r"Undiscounted|Held|LoansAndAdvances|DebtSecurities(?!.*(?:Issued|Borrowing))")

# Items that net debt counts as cash
SECURITIES = ("securities_current", "marketable_shares", "other_short_term_investments", "deposits")
SECURITIES_TAGS = [tag for item in SECURITIES for tag in ITEMS[item][1]]
# These may be long-term or only in the notes: facts.check_securities decides
DOUBTFUL_SECURITIES = {MARKETABLE_SECURITIES, MARKETABLE_SHARES, AVAILABLE_FOR_SALE,
                       LINE_OF_DEPOSITS}

# Each kind is measured in its own way, so none includes another. The two tags of the second one mean
# the same.
_MEASURED = "ifrs-full:CurrentFinancialAssets"
FINANCIAL_ASSET_KINDS = [
    [f"{_MEASURED}AtFairValueThroughProfitOrLoss"],
    [f"{_MEASURED}MeasuredAtFairValueThroughOtherComprehensiveIncome",
     f"{_MEASURED}AtFairValueThroughOtherComprehensiveIncome"],
    [f"{_MEASURED}AtAmortisedCost"]]

# The lines that make up the current assets
CURRENT_ASSETS = {"us-gaap:AssetsCurrent", "ifrs-full:CurrentAssets"}
CURRENT_ASSET_LINES = {
    "us-gaap:CashAndCashEquivalentsAtCarryingValue", "us-gaap:AccountsReceivableNetCurrent",
    "us-gaap:InventoryNet", "us-gaap:PrepaidExpenseAndOtherAssetsCurrent",
    "ifrs-full:CashAndCashEquivalents", "ifrs-full:CurrentTradeReceivables",
    "ifrs-full:Inventories", "ifrs-full:CurrentTaxAssetsCurrent",
    "ifrs-full:CurrentDerivativeFinancialAssets",
    "ifrs-full:CurrentPrepaymentsAndOtherCurrentAssets",
    *SECURITIES_TAGS} - DOUBTFUL_SECURITIES
# Lines in some reports, but part of another line or only in the notes of others
HELD_FOR_SALE = {
    "us-gaap:AssetsOfDisposalGroupIncludingDiscontinuedOperation",
    "us-gaap:AssetsOfDisposalGroupIncludingDiscontinuedOperationCurrent"}
OTHER_CURRENT_ASSETS = {
    *(f"us-gaap:{tag}" for tag in (
        "ReceivablesNetCurrent", "AccountsNotesAndLoansReceivableNetCurrent",
        "AccountsAndOtherReceivablesNetCurrent", "NontradeReceivablesCurrent",
        "OtherReceivablesNetCurrent", "OtherAssetsCurrent", "PrepaidExpenseCurrent",
        "ContractWithCustomerAssetNetCurrent", "IncomeTaxesReceivable",
        "RestrictedCashAndCashEquivalentsAtCarryingValue", "DeferredTaxAssetsNetCurrent",
        "DeferredIncomeTaxAssetsNetCurrent", "AssetsHeldForSaleNotPartOfDisposalGroupCurrent")),
    *(f"ifrs-full:{tag}" for tag in (
        "InventoriesTotal", "Merchandise", "TradeAndOtherCurrentReceivables",
        "TradeAndOtherReceivables", "OtherCurrentReceivables", "OtherCurrentAssets",
        "OtherCurrentNonfinancialAssets", "CurrentTaxAssets", "CurrentContractAssets",
        "CurrentPrepaidExpenses", "CurrentLoansAndReceivables",
        "CurrentPrepaymentsAndCurrentAccruedIncomeOtherThanCurrentContractAssets"))}

# Debt with the finance leases in it, and the principal of debt without them
DEBT_WITH_LEASES = {f"us-gaap:{tag}" for tag in (
    "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
    "DebtAndCapitalLeaseObligations")}
MATURITIES = "us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipal"
DEBT_MATURITIES = {
    f"{MATURITIES}InNextTwelveMonths", f"{MATURITIES}RemainderOfFiscalYear",
    f"{MATURITIES}InYearTwo", f"{MATURITIES}InYearThree", f"{MATURITIES}InYearFour",
    f"{MATURITIES}InYearFive", f"{MATURITIES}AfterYearFive"}

SHORT_TERM_FLOWS = {"us-gaap:ProceedsFromShortTermDebt": 1, "us-gaap:RepaymentsOfShortTermDebt": -1}

# If these are tagged too, the tags of PARTIAL_CAPEX are only a part of the capital expenditure
OTHER_INVESTMENTS = {f"us-gaap:{tag}" for tag in (
    "PaymentsToAcquireResidentialRealEstate", "PaymentsToAcquireCommercialRealEstate",
    "PaymentsToAcquireRealEstate", "PaymentsToAcquireOtherRealEstate",
    "PaymentsToAcquireRealEstateHeldForInvestment", "PaymentsToAcquireAndDevelopRealEstate",
    "PaymentsToDevelopRealEstateAssets")}

# The lines of non-current and current liabilities in ESEF reports, without leases and with the
# total first
LIABILITY_LINES = {
    "noncurrent": [f"ifrs-full:{tag}" for tag in (
        "NoncurrentLiabilities", "NoncurrentFinancialLiabilities",
        "NoncurrentFinancialLiabilitiesAtAmortisedCost", "OtherNoncurrentFinancialLiabilities",
        "NoncurrentDerivativeFinancialLiabilities", "LongtermBorrowings",
        "NoncurrentPortionOfNoncurrentBorrowings", "NoncurrentPortionOfNoncurrentLoansReceived",
        "NoncurrentPortionOfNoncurrentBondsIssued",
        "NoncurrentPortionOfOtherNoncurrentBorrowings", "DeferredTaxLiabilities",
        "CurrentTaxLiabilitiesNoncurrent", "NoncurrentProvisions", "OtherLongtermProvisions",
        "NoncurrentProvisionsForEmployeeBenefits",
        "NoncurrentRecognisedLiabilitiesDefinedBenefitPlan",
        "RecognisedLiabilitiesDefinedBenefitPlan", "NoncurrentPayables",
        "NoncurrentContractLiabilities", "OtherNoncurrentLiabilities",
        "OtherNoncurrentNonfinancialLiabilities")],
    "current": [f"ifrs-full:{tag}" for tag in (
        "CurrentLiabilities", "CurrentFinancialLiabilities",
        "CurrentFinancialLiabilitiesAtAmortisedCost", "OtherCurrentFinancialLiabilities",
        "CurrentDerivativeFinancialLiabilities", "ShorttermBorrowings",
        "CurrentPortionOfLongtermBorrowings",
        "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
        "CurrentLoansReceivedAndCurrentPortionOfNoncurrentLoansReceived",
        "CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued",
        "OtherCurrentBorrowingsAndCurrentPortionOfOtherNoncurrentBorrowings",
        "TradeAndOtherPayables", "TradeAndOtherCurrentPayables",
        "TradeAndOtherCurrentPayablesToTradeSuppliers", "OtherCurrentPayables",
        "CurrentDividendPayables", "AccrualsClassifiedAsCurrent",
        "CurrentAccruedExpensesAndOtherCurrentLiabilities",
        "CurrentTaxLiabilities", "CurrentTaxLiabilitiesCurrent", "CurrentProvisions",
        "CurrentProvisionsForEmployeeBenefits", "CurrentContractLiabilities",
        "OtherCurrentLiabilities", "OtherCurrentNonfinancialLiabilities")],
}

# Tags that are read although some of them belong to no item
LINE_TAGS = {EXPLORATION, EXPLORATION_ASSETS, SOLD_DEPRECIATION, CASH_EQUIVALENTS, MINORITY_PROFIT,
             DEPRECIATION, AMORTIZATION, AMORTIZATION_LINE,
             LEASE_AMORTIZATION, *(tag for pair in IFRS_DEPRECIATION for tag in pair),
             *NET_BANK_INCOME, *SHORT_TERM_FLOWS, *LOSS_TAGS, BASIC_COUNT, ISSUED_TAG,
             "ifrs-full:CommercialPapersIssued", FINANCING_LIABILITIES, *CURRENT_ASSETS,
             *(tag for tags in RESTRICTED_LINES for tag in tags),
             *CURRENT_ASSET_LINES, *HELD_FOR_SALE, *OTHER_CURRENT_ASSETS,
             *LIABILITY_LINES["noncurrent"], *LIABILITY_LINES["current"],
             *DEBT_WITH_LEASES, *DEBT_MATURITIES, *OTHER_INVESTMENTS,
             *(tag for tags in FINANCIAL_ASSET_KINDS for tag in tags)}


def is_other_debt_tag(tag: str) -> bool:
    if ":" not in tag or tag.startswith(("dei:", "srt:")) or tag in TAG_TO_ITEMS:
        return False
    if tag.startswith("us-gaap:"):
        return tag in US_DEBT_LINES
    local = tag.split(":", 1)[1]
    return bool(_DEBT_WORDS.search(local)) and not _NOT_DEBT.search(local)


# [(item, priority)]
def items_for(tag: str) -> list[tuple[str, int]]:
    if tag in TAG_TO_ITEMS:
        return TAG_TO_ITEMS[tag]
    return [(COMPANY_DEBT, 0)] if is_other_debt_tag(tag) else []
