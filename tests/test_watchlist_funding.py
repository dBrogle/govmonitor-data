"""Offline tests for sponsor funding on watched bills, and for the FEC paging it depends on."""

from services.campaign_finance.fec import FECService
from services.watchlist.funding import pac_kind, pac_organization, summarize_funding

TOTALS = {
    "cycle": 2026, "committee_id": "C1", "committee_name": "SMITH FOR CONGRESS",
    "coverage_end_date": "2026-11-23T00:00:00", "transaction_coverage_date": "2026-09-30",
    "receipts": 1000.0, "individual_itemized_contributions": 600.0,
    "individual_unitemized_contributions": 100.0, "other_political_committee_contributions": 300.0,
}
COMPANY = {"name": "ACME INC. PAC", "organization_type_full": "Corporation",
           "affiliated_committee_name": "ACME INC.", "committee_type": "Q", "designation_full": "Unauthorized"}
LEADERSHIP = {"name": "BIG TENT PAC", "organization_type_full": None, "committee_type": "Q",
              "designation_full": "Leadership PAC", "affiliated_committee_name": "NONE"}


def _r(cid, amount, name="X", memo=None):
    return {"contributor_id": cid, "contributor_name": name, "contribution_receipt_amount": amount, "memo_code": memo}


def test_kind_comes_from_the_fec_registration():
    assert pac_kind(COMPANY) == "company"
    assert pac_kind(LEADERSHIP) == "leadership_pac"
    assert pac_kind({"committee_type": "H"}) == "candidate_committee"
    assert pac_kind(None) == "pac"


def test_leadership_flag_alone_is_not_trusted():
    law_firm = {"leadership_pac": "X", "designation_full": "Unauthorized", "committee_type": "Q"}
    assert pac_kind(law_firm) == "pac"


def test_organization_only_for_sponsored_pacs():
    assert pac_organization(COMPANY) == "ACME INC."
    assert pac_organization(LEADERSHIP) is None
    assert pac_organization({**COMPANY, "affiliated_committee_name": "NONE"}) is None


def test_receipts_are_summed_per_donor_and_grouped_by_kind():
    receipts = [_r("C2", 5000, "ACME PAC"), _r("C2", 5000, "ACME PAC"), _r("C3", 2000, "BIG TENT"),
                _r("C1", 9999, "own committee"), _r("C4", 700, memo="X"), _r(None, 50)]
    out = summarize_funding(TOTALS, receipts, {"C2": COMPANY, "C3": LEADERSHIP}, own_committee_ids={"C1"})
    assert [(d["committee_id"], d["total"]) for d in out["pac_donors"]] == [("C2", 10000.0), ("C3", 2000.0)]
    assert out["pac_donors"][0]["organization"] == "ACME INC."
    assert out["pac_kinds"] == [{"kind": "company", "total": 10000.0, "count": 1},
                                {"kind": "leadership_pac", "total": 2000.0, "count": 1}]
    assert out["itemized_pac_total"] == 12000.0
    assert out["pac_total"] == 300.0  # the report summary, not our sum
    assert (out["totals_through"], out["donors_through"]) == ("2026-11-23", "2026-09-30")
    assert sum(c["amount"] for c in out["components"]) == 1000.0


def test_a_refunded_donor_drops_out():
    out = summarize_funding(TOTALS, [_r("C2", 5000), _r("C2", -5000)], {}, own_committee_ids=set())
    assert out["pac_donors"] == []


class _KeysetFEC(FECService):
    """Serves 250 rows the way Schedule A does: by cursor, ignoring `page`."""

    def __init__(self):
        super().__init__(api_key="k")
        self.calls = []

    def _fetch_page(self, url, params):
        self.calls.append(params)
        start = int(params.get("last_index", 0))
        rows = [{"n": i} for i in range(start, min(start + 100, 250))]
        return {"results": rows, "pagination": {"pages": 3, "last_indexes": {"last_index": str(start + 100)}}}


def test_keyset_endpoints_are_walked_by_cursor_not_page_number():
    svc = _KeysetFEC()
    _, rows = svc.fetch_pages("schedules/schedule_a/", {})
    assert [r["n"] for r in rows] == list(range(250))  # each row once, none repeated
    assert "page" not in svc.calls[1]


def test_max_pages_caps_a_keyset_walk():
    _, rows = _KeysetFEC().fetch_pages("schedules/schedule_a/", {}, max_pages=2)
    assert len(rows) == 200
