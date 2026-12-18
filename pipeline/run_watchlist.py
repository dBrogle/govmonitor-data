"""Bills-of-concern tracker.

Refreshes every bill listed in `pipeline/bills_of_concern.json` and writes one file per bill
to `pipeline/output/w1_watchlist/`, which the web app seeds into its "Bills of concern" tab.

Separate from `run.py` for the same reason `run_executive.py` is: it shares no state with the
candidate pipeline. It also ALWAYS refetches — a watched bill is one we expect to change, so
the permanent API cache the other stages rely on would freeze it at first sight.

Run from the data/ directory:
    python pipeline/run_watchlist.py

To watch another bill, add an entry to bills_of_concern.json and re-run.

Each bill's sponsor and original cosponsors (the first few) also get a `funding` block: their
campaign's money mix and PAC donors for the election cycle the bill was introduced in. Set
`funding_cycle` on an entry to pin a different cycle.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from services.campaign_finance.fec import FECService
from services.congress.congress import BASE_URL, CongressService
from services.watchlist.funding import fetch_funding
from services.watchlist.tracker import track_bill

PIPELINE_DIR = Path(__file__).parent
WATCHLIST = PIPELINE_DIR / "bills_of_concern.json"
OUTPUT_DIR = PIPELINE_DIR / "output" / "w1_watchlist"
ROSTER = PIPELINE_DIR / "candidates.json"

# Funding is fetched for the people who put the bill forward, not everyone who later signs
# on: a popular bill can collect hundreds of cosponsors.
MAX_FUNDED_MEMBERS = 4


def _funding_cycle(entry: dict, bill: dict) -> int:
    """FEC cycles are named for their even election year: 2025 and 2026 are both cycle 2026."""
    if entry.get("funding_cycle"):
        return int(entry["funding_cycle"])
    year = int((bill.get("introduced_date") or entry["added_on"])[:4])
    return year + year % 2


def attach_funding(fec: FECService, bill: dict, entry: dict, fec_ids: dict[str, str], previous: dict) -> None:
    """Add `funding` to the sponsor(s) and original cosponsors, in place.

    A failed lookup keeps the block from the last good run rather than dropping it.
    """
    cycle = _funding_cycle(entry, bill)
    old = {m["bioguide_id"]: m.get("funding")
           for m in previous.get("sponsors", []) + previous.get("cosponsors", [])}
    backers = bill["sponsors"] + [c for c in bill["cosponsors"] if c.get("is_original")]
    for member in backers[:MAX_FUNDED_MEMBERS]:
        bioguide = member["bioguide_id"]
        fec_id = fec_ids.get(bioguide)
        if not fec_id:
            print(f"    [funding] {member['last_name']}: not in candidates.json, skipped")
            continue
        try:
            member["funding"] = fetch_funding(fec, fec_id, cycle)
        except Exception as e:  # noqa: BLE001
            print(f"    [funding] {member['last_name']}: {e} (keeping last good data)")
            member["funding"] = old.get(bioguide)


def _load_api_keys() -> list[str]:
    keys = [v for k, v in sorted(os.environ.items()) if k.startswith("CONGRESS_API_KEY") and v]
    if not keys:
        sys.exit("[error] no CONGRESS_API_KEY* set in .env")
    return keys


def main() -> None:
    entries = json.loads(WATCHLIST.read_text())
    keys = _load_api_keys()
    svc = CongressService(api_key=keys)
    fec = FECService(api_key=keys)  # api.data.gov keys serve both APIs
    fec_ids = {c["bioguide_id"]: c["fec_id"] for c in json.loads(ROSTER.read_text())
               if c.get("bioguide_id") and c.get("fec_id")}

    def fetch(endpoint: str, params: dict) -> dict:
        return svc._fetch_page(f"{BASE_URL}/{endpoint}", params)  # uncached by design

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    wanted, failed = set(), 0
    for entry in entries:
        tag = f"{entry['type']} {entry['number']}"
        try:
            bill = track_bill(fetch, entry)
        except Exception as e:  # noqa: BLE001 — keep the last good file for this bill
            failed += 1
            wanted.add(f"{entry['congress']}_{entry['type'].upper()}_{entry['number']}.json")
            print(f"  [error] {tag}: {e}")
            continue
        out = OUTPUT_DIR / f"{bill['id']}.json"
        previous = json.loads(out.read_text()) if out.exists() else {}
        attach_funding(fec, bill, entry, fec_ids, previous)
        out.write_text(json.dumps(bill, indent=2))
        wanted.add(f"{bill['id']}.json")
        print(f"  {tag}: {bill['status']['label']} · {len(bill['cosponsors'])} cosponsor(s) · "
              f"{len(bill['votes'])} recorded vote(s)")

    # A bill taken off the list must leave the site too.
    for stale in OUTPUT_DIR.glob("*.json"):
        if stale.name not in wanted:
            stale.unlink()
            print(f"  removed {stale.name} (no longer on the list)")

    if failed:
        sys.exit(f"{failed} bill(s) failed to refresh")


if __name__ == "__main__":
    main()
