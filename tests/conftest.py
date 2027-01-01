from __future__ import annotations

import pytest


def edgar_fact(val, end, accn, filed, start=None, form="10-K"):
    f = {"end": end, "val": val, "accn": accn, "fy": int(end[:4]), "fp": "FY",
         "form": form, "filed": filed}
    if start:
        f["start"] = start
    return f


# {chart title: (first row, first column, last row)}, counted from 1
def chart_places(sheet):
    return {"".join(run.t for run in chart.title.tx.rich.p[0].r):
            (chart.anchor._from.row + 1, chart.anchor._from.col + 1,
             chart.anchor.to.row + bool(chart.anchor.to.rowOff))
            for chart in sheet._charts}


# {chart title: the values of each series}, in the order the charts were placed
def chart_ranges(sheet):
    return {"".join(run.t for run in chart.title.tx.rich.p[0].r):
            [s.val.numRef.f.replace("'", "").replace("$", "") for s in chart.series]
            for chart in sheet._charts}


# Two 10-Ks, of which the later one restates the revenue of 2023
@pytest.fixture
def edgar_payload():
    a23, a24 = "0000000001-24-000001", "0000000001-25-000001"
    return {
        "cik": 1,
        "entityName": "Test Corp",
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": [
                    edgar_fact(1000, "2023-12-31", a23, "2024-02-15", start="2023-01-01"),
                    edgar_fact(1050, "2023-12-31", a24, "2025-02-14", start="2023-01-01"),
                    edgar_fact(1200, "2024-12-31", a24, "2025-02-14", start="2024-01-01"),
                    # Q4 inside the 10-K: must be ignored
                    edgar_fact(300, "2024-12-31", a24, "2025-02-14", start="2024-10-01"),
                    # 10-Q: must be ignored
                    edgar_fact(250, "2024-03-31", "0000000001-24-000002", "2024-05-01",
                               start="2024-01-01", form="10-Q"),
                ]}},
                # lower priority than Revenues: must lose
                "SalesRevenueNet": {"units": {"USD": [
                    edgar_fact(999, "2024-12-31", a24, "2025-02-14", start="2024-01-01"),
                ]}},
                "NetIncomeLoss": {"units": {"USD": [
                    edgar_fact(100, "2024-12-31", a24, "2025-02-14", start="2024-01-01"),
                ]}},
                "Assets": {"units": {"USD": [
                    edgar_fact(5000, "2023-12-31", a24, "2025-02-14"),
                    edgar_fact(6000, "2024-12-31", a24, "2025-02-14"),
                    # not a fiscal year-end in this filing: must be ignored
                    edgar_fact(5500, "2024-06-30", a24, "2025-02-14"),
                ]}},
                "Liabilities": {"units": {"USD": [
                    edgar_fact(3500, "2024-12-31", a24, "2025-02-14"),
                ]}},
                "StockholdersEquity": {"units": {"USD": [
                    edgar_fact(2500, "2024-12-31", a24, "2025-02-14"),
                ]}},
                "EarningsPerShareBasic": {"units": {"USD/shares": [
                    edgar_fact(1.5, "2024-12-31", a24, "2025-02-14", start="2024-01-01"),
                ]}},
            }
        },
    }


@pytest.fixture
def xbrl_json_payload():
    def fact(concept, value, period, unit="iso4217:EUR", **extra):
        dims = {"concept": concept, "entity": "scheme:LEI", "period": period, "unit": unit}
        dims.update(extra)
        return {"value": value, "decimals": -6, "dimensions": dims}

    fy24 = "2024-01-01T00:00:00/2025-01-01T00:00:00"
    fy23 = "2023-01-01T00:00:00/2024-01-01T00:00:00"
    return {"documentInfo": {"documentType": "https://xbrl.org/2021/xbrl-json"},
            "facts": {
                "f1": fact("ifrs-full:Revenue", "2000.0", fy24),
                "f2": fact("ifrs-full:Revenue", "1800.0", fy23),
                "f3": fact("ifrs-full:ProfitLossAttributableToOwnersOfParent", "150.0", fy24),
                "f4": fact("ifrs-full:ProfitLoss", "160.0", fy24),
                "f5": fact("ifrs-full:Assets", "9000.0", "2025-01-01T00:00:00"),
                "f6": fact("ifrs-full:Liabilities", "5000.0", "2025-01-01T00:00:00"),
                "f7": fact("ifrs-full:Equity", "4000.0", "2025-01-01T00:00:00"),
                # segment breakdown: must be ignored
                "f8": fact("ifrs-full:Revenue", "700.0", fy24,
                           **{"ifrs-full:SegmentsAxis": "x:SegmentA"}),
                # text-like fact without unit: ignored
                "f9": {"value": "Nokia", "dimensions": {
                    "concept": "ifrs-full:NameOfReportingEntityOrOtherMeansOfIdentification",
                    "entity": "scheme:LEI", "period": fy24}},
            }}
