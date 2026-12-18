"""Who funds a watched bill's sponsors: the campaign's money mix and its largest PAC donors.

Deliberately one hop only. A receipt on FEC Schedule A line 11C says "this committee gave this
campaign this much", and that is all we report. We do not trace a PAC's own donors through to
the candidate (the dollars are pooled, so nobody can say whose money it was), and we do not
rank donors by importance: the list is ordered by amount and labelled with the FEC's own
classification of who sponsors each PAC.

`summarize_funding` is pure; `fetch_funding` does the I/O through an FECService.
"""

from datetime import datetime, timezone

# Receipt categories of committee/{id}/totals/, in display order. They sum to `receipts`.
BUCKETS: list[tuple[str, str, list[str]]] = [
    ("individual_large", "Individuals giving over $200", ["individual_itemized_contributions"]),
    ("individual_small", "Individuals giving $200 or less", ["individual_unitemized_contributions"]),
    ("pac", "PACs and other committees", ["other_political_committee_contributions"]),
    ("party", "Party committees", ["political_party_committee_contributions"]),
    ("transfers", "Transfers from linked committees", ["transfers_from_other_authorized_committee"]),
    ("self_funding", "The candidate's own money", ["candidate_contribution"]),
    ("other", "Other receipts", ["offsets_to_operating_expenditures", "other_receipts"]),
]

# FEC organization type → what kind of body stands behind the PAC.
ORG_KINDS = {
    "corporation": "company",
    "trade association": "trade_association",
    "labor organization": "labor_union",
    "membership organization": "membership_org",
    "cooperative": "cooperative",
    "corporation without capital stock": "company",
}

_NO_ORG = {"", "NONE", "N/A", "NA"}


def pac_kind(detail: dict | None) -> str:
    """Classify a contributing committee from its FEC registration alone."""
    d = detail or {}
    org = (d.get("organization_type_full") or "").strip().lower()
    if org in ORG_KINDS:
        return ORG_KINDS[org]
    # The designation is the reliable signal; the separate `leadership_pac` flag is also set
    # on committees that are not leadership PACs (a law firm's PAC, for one).
    if (d.get("designation_full") or "").lower() == "leadership pac":
        return "leadership_pac"
    if (d.get("committee_type") or "") in {"H", "S", "P"}:
        return "candidate_committee"
    if (d.get("committee_type") or "") in {"X", "Y"}:
        return "party"
    return "pac"


def pac_organization(detail: dict | None) -> str | None:
    """The sponsoring organization the PAC registered with the FEC, if it named one.

    Only for PACs with a sponsoring body. On other committees the same field holds unrelated
    things (a joint fundraising partner, say), and showing it would invent a backer.
    """
    d = detail or {}
    if pac_kind(d) not in set(ORG_KINDS.values()):
        return None
    name = (d.get("affiliated_committee_name") or "").strip()
    return None if name.upper() in _NO_ORG else name


def _date(value: str | None) -> str | None:
    return value[:10] if value else None


def summarize_funding(totals: dict, receipts: list[dict], details: dict[str, dict], *,
                      own_committee_ids: set[str]) -> dict:
    """Build the funding block from a committee's cycle totals and its line-11C receipts.

    `receipts` must be the committee's complete set of PAC receipts for the cycle, each one
    once. `details` maps contributor committee id → raw FEC committee record.
    """
    total = float(totals.get("receipts") or 0.0)
    components = []
    for key, label, fields in BUCKETS:
        amount = sum(float(totals.get(f) or 0.0) for f in fields)
        if amount:
            components.append({"key": key, "label": label, "amount": round(amount, 2)})

    by_pac: dict[str, dict] = {}
    for r in receipts:
        cid = r.get("contributor_id")
        # Memo lines repeat money already counted on another line of the same report.
        if not cid or cid in own_committee_ids or r.get("memo_code") == "X":
            continue
        row = by_pac.setdefault(cid, {"committee_id": cid, "name": r.get("contributor_name") or cid, "total": 0.0})
        row["total"] += float(r.get("contribution_receipt_amount") or 0.0)

    ranked = sorted((p for p in by_pac.values() if p["total"] > 0), key=lambda p: (-p["total"], p["name"]))
    donors = []
    for p in ranked:
        d = details.get(p["committee_id"])
        donors.append({
            "committee_id": p["committee_id"],
            "name": (d or {}).get("name") or p["name"],
            "organization": pac_organization(d),
            "kind": pac_kind(d),
            "total": round(p["total"], 2),
        })

    by_kind: dict[str, dict] = {}
    for d in donors:
        k = by_kind.setdefault(d["kind"], {"kind": d["kind"], "total": 0.0, "count": 0})
        k["total"] = round(k["total"] + d["total"], 2)
        k["count"] += 1

    return {
        "cycle": totals.get("cycle"),
        "committee_id": totals.get("committee_id"),
        "committee_name": totals.get("committee_name"),
        # Totals come from report summaries; the itemized donor list can lag a report behind.
        "totals_through": _date(totals.get("coverage_end_date")),
        "donors_through": _date(totals.get("transaction_coverage_date")),
        "total_receipts": round(total, 2),
        "components": components,
        "pac_total": round(float(totals.get("other_political_committee_contributions") or 0.0), 2),
        "itemized_pac_total": round(sum(d["total"] for d in donors), 2),
        "pac_kinds": sorted(by_kind.values(), key=lambda k: -k["total"]),
        # Every PAC donor, largest first. Many tie at the contribution limit, so any "top N"
        # cut would be alphabetical in disguise; the page groups them by kind instead.
        "pac_donors": donors,
    }


def fetch_funding(svc, fec_id: str, cycle: int) -> dict | None:
    """Fetch and summarize one candidate's principal campaign committee for `cycle`.

    Totals and receipts are fetched fresh (a watched bill's sponsors keep raising money);
    committee registrations change rarely, so those use the service's cache.
    """
    committees = svc.get_committees(fec_id, cycle)
    principal = next((c for c in committees if c.designation == "P"), None)
    if principal is None:
        return None

    _, rows = svc.fetch_pages(f"committee/{principal.committee_id}/totals/", {"cycle": cycle}, max_pages=1)
    if not rows:
        return None
    totals = rows[0]

    _, receipts = svc.fetch_pages("schedules/schedule_a/", {
        "committee_id": principal.committee_id,
        "two_year_transaction_period": cycle,
        "line_number": "F3-11C",
        "sort": "-contribution_receipt_amount",
    })

    own = {c.committee_id for c in committees}
    details = {}
    for cid in sorted({r.get("contributor_id") for r in receipts} - own - {None}):
        try:
            found = svc._get(f"committee/{cid}/", {}, folder="fundraising/committee_details").get("results", [])
        except Exception as e:  # noqa: BLE001 — the donor still shows, just without a kind
            print(f"  [warning] committee detail for {cid}: {e}")
            continue
        if found:
            details[cid] = found[0]
    summary = summarize_funding(totals, receipts, details, own_committee_ids=own)
    summary["fec_id"] = fec_id
    summary["fetched_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return summary
