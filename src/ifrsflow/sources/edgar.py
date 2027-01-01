from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path

import requests

from ifrsflow.files import write_file
from ifrsflow.http import HttpClient, default_client, is_not_found
from ifrsflow.models import Company, RawFiling
from ifrsflow.progress import waiting

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
HEADER_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{accession}.hdr.sgml"
ANNUAL_FORMS = ("10-K", "20-F", "40-F")
REPORT_FORMS = {"10-K", "10-KT", "10-Q", "10-QT", "20-F", "40-F"}
COVER_PAGE = 50  # facts; a report has hundreds
FUND_FORMS = {"N-CEN", "NPORT-P", "N-CSR"}  # only investment funds file these
SUCCESSOR_FORMS = {"8-K12B", "8-K12G3"}  # "we took the place of another listed company"
# Filed by the old and the new company together, for the shares and bonds they have on offer
JOINT_FORMS = {"POSASR", "POS AM", "S-3ASR", "424B2", "424B3", "424B5"} | SUCCESSOR_FORMS
log = logging.getLogger(__name__)


class EdgarSource:
    name = "edgar"

    def __init__(self, raw_dir: Path = Path("data/raw/edgar"),
                 http: HttpClient | None = None) -> None:
        self.raw_dir = Path(raw_dir)
        self._http = http

    def can_handle(self, company: Company) -> bool:
        return company.cik is not None

    def fetch(self, company: Company, offline: bool = False) -> RawFiling:
        path = self.raw_dir / f"{company.cik}.json"
        if offline:
            if not path.exists():
                raise FileNotFoundError(f"no downloaded EDGAR data at {path}")
        else:
            http = self._http or default_client()
            with waiting(f"downloading {company.name} from SEC EDGAR"):
                content, note = self._download(http, company)
            if not _has_annual(json.loads(content)) and _has_annual(_last_download(path)):
                raise LookupError(f"SEC EDGAR's answer for {company.name} lacks the annual reports "
                                  "that the last download had, so the old file is kept. Try again "
                                  "later, or use --offline")
            if note:
                log.warning(note)
            write_file(path, content)
            _save_reports(http, company.cik, _reports_path(path))
        return RawFiling(company.company_id, self.name, str(path))

    # The company's figures, and a note if some are from the company before it
    @staticmethod
    def _download(http: HttpClient, company: Company) -> tuple[bytes, str]:
        try:
            resp = http.get(COMPANYFACTS_URL.format(cik=company.cik))
        except requests.HTTPError as exc:
            if not is_not_found(exc):
                raise
            if FUND_FORMS & set(_filings(http, company.cik)["form"]):
                raise LookupError(f"{company.name} is a fund. Funds have no company reports, so "
                                  "only companies can be used") from None
            raise LookupError(
                f"SEC EDGAR has no figures for {company.name}. Some foreign companies have a US "
                "ticker but do not report in the US: try the name or LEI") from None
        payload = resp.json()  # a broken download must not replace a good file
        if not payload.get("facts"):
            raise LookupError(f"SEC EDGAR sent no annual-report figures for {company.name}. Try "
                              "again later")
        if _has_annual(payload):
            return resp.content, ""

        old = _predecessor(http, company.cik)
        if old is None:
            return resp.content, ""
        _add_facts(payload, http.get_json(COMPANYFACTS_URL.format(cik=old["cik"])))
        payload["predecessor"] = old["cik"]
        return json.dumps(payload).encode(), (
            f"{company.name} is new after a reorganisation and has no annual report yet. The "
            f"earlier figures are from the reports of {old['name']} (CIK {int(old['cik'])})")


# The newest thousand or so filings: {"form": [...], "accessionNumber": [...], ...}
def _filings(http: HttpClient, cik: str) -> dict:
    return http.get_json(SUBMISSIONS_URL.format(cik=cik))["filings"]["recent"]


def _reports_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}-reports.json")


# Only for a warning, so the program works without it
def _save_reports(http: HttpClient, cik: str, path: Path) -> None:
    try:
        filings = _filings(http, cik)
        columns = (filings[key] for key in ("form", "filingDate", "accessionNumber"))
        reports = [row for row in zip(*columns) if row[0] in REPORT_FORMS]
    except (requests.RequestException, KeyError, ValueError):
        log.warning("SEC's list of filings could not be downloaded, so it is not known if there "
                    "is a newer report than the figures")
        return
    write_file(path, json.dumps(reports).encode())


# The newest report whose figures SEC's data does not have, for example "10-Q filed 2026-11-05".
# They can be missing for months (Duke Energy, 2026). Of some reports it has the cover page only.
def newer_report(path: Path) -> str | None:
    if not _reports_path(path).exists():
        return None
    payload = json.loads(path.read_bytes())
    facts = Counter(fact["accn"] for tags in payload["facts"].values() for body in tags.values()
                    for found in body["units"].values() for fact in found)
    reports = json.loads(_reports_path(path).read_bytes())
    if not reports:
        return None
    form, filed, number = max(reports, key=lambda report: report[1])
    return f"{form} filed {filed}" if facts[number] < COVER_PAGE else None


def _last_download(path: Path) -> dict:
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):  # there is none, or it is damaged
        return {}


def _has_annual(payload: dict) -> bool:
    return any(fact["form"].startswith(ANNUAL_FORMS)
               for tags in payload.get("facts", {}).values() for body in tags.values()
               for facts in body["units"].values() for fact in facts)


# The company whose place this one took. SEC has no field for it, but the two sign some filings
# together. Subsidiaries sign them too, so it must be in the same industry and no longer listed.
def _predecessor(http: HttpClient, cik: str) -> dict | None:
    new = http.get_json(SUBMISSIONS_URL.format(cik=cik))
    filings = new["filings"]["recent"]
    if not SUCCESSOR_FORMS & set(filings["form"]):
        return None
    joint = [number for form, number in zip(filings["form"], filings["accessionNumber"])
             if form in JOINT_FORMS]
    seen = {cik}
    for number in joint[:-6:-1]:  # the five oldest
        header = http.get(HEADER_URL.format(cik=int(cik), folder=number.replace("-", ""),
                                            accession=number)).text
        for other in re.findall(r"<CIK>(\d{10})", header):
            if other in seen:
                continue
            seen.add(other)
            old = http.get_json(SUBMISSIONS_URL.format(cik=other))
            if old["sic"] == new["sic"] and not old["tickers"] and any(
                    f.startswith(ANNUAL_FORMS) for f in old["filings"]["recent"]["form"]):
                return {"cik": other, "name": old["name"]}
    return None


def _add_facts(payload: dict, earlier: dict) -> None:
    for taxonomy, tags in earlier["facts"].items():
        for tag, body in tags.items():
            mine = payload["facts"].setdefault(taxonomy, {}).setdefault(
                tag, {**body, "units": {}})
            for unit, facts in body["units"].items():
                mine["units"][unit] = facts + mine["units"].get(unit, [])
