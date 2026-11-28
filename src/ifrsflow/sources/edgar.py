from __future__ import annotations

from ifrsflow.models import Company, RawFiling

# TODO (you): verify these against SEC's documentation before relying on them.
# - Company facts: https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json
#   (CIK zero-padded to 10 digits)
# - Ticker -> CIK map: https://www.sec.gov/files/company_tickers.json
# - SEC requires a descriptive User-Agent header and limits request rate.


class EdgarSource:
    name = "edgar"

    def can_handle(self, company: Company) -> bool:
        return company.cik is not None

    def fetch(self, company: Company) -> RawFiling:
        # TODO (you): GET the companyfacts JSON, write it to data/raw/edgar/<cik>.json,
        # return RawFiling. Use SEC_USER_AGENT from the environment.
        raise NotImplementedError
