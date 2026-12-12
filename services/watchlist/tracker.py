"""Track a hand-picked list of bills: who sponsored them, where they stand, who voted how.

Unlike the congressional pipeline, which fetches each bill once and keeps it, a watched bill
is expected to CHANGE — cosponsors sign on, committees act, votes happen. So nothing here
reads the on-disk API cache: `fetch` must always hit Congress.gov.

`fetch(endpoint, params) -> dict` is injected so the assembly logic is testable offline.
"""

import re
from datetime import datetime, timezone
from typing import Callable

Fetch = Callable[[str, dict], dict]

# Ordered: a bill's stage is the LAST of these that any of its actions matches. Patterns are
# anchored on Congress.gov's own action phrasing rather than action codes, which differ by
# source system (House floor, Senate, Library of Congress) for the same event.
STAGES: list[tuple[str, str, re.Pattern | None]] = [
    ("introduced", "Introduced", None),
    ("in_committee", "In committee", re.compile(r"^Referred to ", re.I)),
    ("reported", "Reported by committee",
     re.compile(r"Ordered to be Reported|^Reported (by|\(Amended\)|to )|Placed on .* Calendar", re.I)),
    ("passed_house", "Passed the House", re.compile(r"Passed/agreed to in House|^On passage Passed|"
                                                    r"On motion to suspend the rules and pass the bill.* Agreed to", re.I)),
    ("passed_senate", "Passed the Senate", re.compile(r"Passed/agreed to in Senate|^Passed Senate", re.I)),
    ("to_president", "Sent to the President", re.compile(r"Presented to President", re.I)),
    ("vetoed", "Vetoed", re.compile(r"Vetoed by President", re.I)),
    ("became_law", "Became law", re.compile(r"Became Public Law", re.I)),
]

YEA = {"yea", "aye"}
NAY = {"nay", "no"}


def derive_stage(actions: list[dict], origin_chamber: str | None = None) -> dict:
    """Furthest stage reached. A Senate bill that passed only the Senate must not be shown
    as further along than a House bill that passed only the House, so when exactly one
    chamber has passed it the label names that chamber, and both become 'passed_both'."""
    reached = {"introduced"}
    for a in actions:
        text = a.get("text") or ""
        for key, _, pat in STAGES:
            if pat and pat.search(text):
                reached.add(key)
    if {"passed_house", "passed_senate"} <= reached and not reached & {"to_president", "vetoed", "became_law"}:
        return {"stage": "passed_both", "label": "Passed both chambers"}
    for key, label, _ in reversed(STAGES):
        if key in reached:
            return {"stage": key, "label": label}
    return {"stage": "introduced", "label": "Introduced"}


def _member(m: dict) -> dict:
    return {
        "bioguide_id": m.get("bioguideId"),
        "first_name": m.get("firstName"),
        "last_name": m.get("lastName"),
        "party": m.get("party"),
        "state": m.get("state"),
        "district": m.get("district"),
    }


def dedupe_actions(actions: list[dict]) -> list[dict]:
    """Congress.gov lists most events twice, once per source system ("Introduced in House"
    from the House and again from the Library of Congress). Keep the first of each
    (date, text) pair, newest first."""
    seen, out = set(), []
    for a in actions:
        key = (a.get("actionDate"), (a.get("text") or "").strip())
        if key in seen:
            continue
        seen.add(key)
        out.append({"date": a.get("actionDate"), "text": (a.get("text") or "").strip()})
    out.sort(key=lambda a: a["date"] or "", reverse=True)
    return out


def recorded_votes(actions: list[dict]) -> list[dict]:
    """Unique roll calls referenced by a bill's actions, newest first. The same roll call
    appears on several action rows, so key on (chamber, session, roll)."""
    seen: dict[tuple, dict] = {}
    for a in actions:
        for rv in a.get("recordedVotes") or []:
            key = (rv.get("chamber"), rv.get("sessionNumber"), rv.get("rollNumber"))
            # Prefer the chamber's own wording over the Library of Congress restatement
            # ("Passed/agreed to in House: On passage Passed by ...").
            text = (a.get("text") or "").strip()
            if key not in seen or len(text) < len(seen[key]["description"]):
                seen[key] = {
                    "chamber": rv.get("chamber"),
                    "session": rv.get("sessionNumber"),
                    "roll_number": rv.get("rollNumber"),
                    "date": (rv.get("date") or a.get("actionDate") or "")[:10],
                    "description": text,
                    "source_url": rv.get("url"),
                }
    return sorted(seen.values(), key=lambda v: (v["date"], v["roll_number"] or 0), reverse=True)


def tally(positions: list[dict]) -> dict:
    """Totals overall and by party, so the page can show the split without re-deriving it."""
    def bucket(p: str) -> str:
        p = (p or "").lower()
        return "yea" if p in YEA else "nay" if p in NAY else "present" if p == "present" else "not_voting"

    total = {"yea": 0, "nay": 0, "present": 0, "not_voting": 0}
    by_party: dict[str, dict] = {}
    for m in positions:
        b = bucket(m["position"])
        total[b] += 1
        by_party.setdefault(m.get("party") or "?", {"yea": 0, "nay": 0, "present": 0, "not_voting": 0})[b] += 1
    return {"total": total, "by_party": by_party}


def _house_positions(fetch: Fetch, congress: int, vote: dict) -> dict:
    data = fetch(f"house-vote/{congress}/{vote['session']}/{vote['roll_number']}/members", {})
    v = data.get("houseRollCallVoteMemberVotes") or {}
    positions = [
        {
            "bioguide_id": m.get("bioguideID"),
            "first_name": m.get("firstName"),
            "last_name": m.get("lastName"),
            "party": m.get("voteParty"),
            "state": m.get("voteState"),
            "position": m.get("voteCast"),
        }
        for m in v.get("results") or []
    ]
    return {"question": v.get("voteQuestion"), "result": v.get("result"), "positions": positions}


def track_bill(fetch: Fetch, entry: dict) -> dict:
    """Assemble everything the page shows for one watched bill."""
    congress, bt, bn = entry["congress"], entry["type"].upper(), str(entry["number"])
    base = f"bill/{congress}/{bt.lower()}/{bn}"

    bill = fetch(base, {}).get("bill")
    if not bill:
        raise LookupError(f"{bt} {bn} ({congress}th) not found on Congress.gov")
    raw_actions = fetch(f"{base}/actions", {"limit": 250}).get("actions") or []
    cosponsors = fetch(f"{base}/cosponsors", {"limit": 250}).get("cosponsors") or []
    committees = fetch(f"{base}/committees", {"limit": 250}).get("committees") or []

    votes = []
    for vote in recorded_votes(raw_actions):
        if vote["chamber"] == "House":
            # A fresh roll call can be listed on the bill before its member file is ready.
            try:
                vote.update(_house_positions(fetch, congress, vote))
            except Exception as e:  # noqa: BLE001 — one missing roll call must not drop the bill
                print(f"    [warning] House roll {vote['roll_number']}: {e}")
                vote.update({"question": None, "result": None, "positions": None})
        else:
            # Congress.gov publishes member-level votes for the House only.
            vote.update({"question": None, "result": None, "positions": None})
        vote["tally"] = tally(vote["positions"]) if vote["positions"] else None
        votes.append(vote)

    latest = bill.get("latestAction") or {}
    return {
        "id": f"{congress}_{bt}_{bn}",
        "congress": congress,
        "bill_type": bt,
        "bill_number": bn,
        "short_name": entry.get("short_name"),
        "note": entry.get("note"),
        "added_on": entry.get("added_on"),
        "title": bill.get("title"),
        "url": bill.get("legislationUrl"),
        "introduced_date": bill.get("introducedDate"),
        "origin_chamber": bill.get("originChamber"),
        "policy_area": (bill.get("policyArea") or {}).get("name"),
        "status": derive_stage(raw_actions, bill.get("originChamber")),
        "latest_action": {"date": latest.get("actionDate"), "text": latest.get("text")},
        "sponsors": [_member(s) for s in bill.get("sponsors") or []],
        "cosponsors": [
            {**_member(c), "date": c.get("sponsorshipDate"),
             "is_original": bool(c.get("isOriginalCosponsor"))}
            for c in cosponsors
        ],
        "committees": [c.get("name") for c in committees if c.get("name")],
        "actions": dedupe_actions(raw_actions),
        "votes": votes,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
