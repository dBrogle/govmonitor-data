"""Bills-of-concern tracker.

Refreshes every bill listed in `pipeline/bills_of_concern.json` and writes one file per bill
to `pipeline/output/w1_watchlist/`, which the web app seeds into its "Bills of concern" tab.

Separate from `run.py` for the same reason `run_executive.py` is: it shares no state with the
candidate pipeline. It also ALWAYS refetches — a watched bill is one we expect to change, so
the permanent API cache the other stages rely on would freeze it at first sight.

Run from the data/ directory:
    python pipeline/run_watchlist.py

To watch another bill, add an entry to bills_of_concern.json and re-run.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from services.congress.congress import BASE_URL, CongressService
from services.watchlist.tracker import track_bill

PIPELINE_DIR = Path(__file__).parent
WATCHLIST = PIPELINE_DIR / "bills_of_concern.json"
OUTPUT_DIR = PIPELINE_DIR / "output" / "w1_watchlist"


def _load_api_keys() -> list[str]:
    keys = [v for k, v in sorted(os.environ.items()) if k.startswith("CONGRESS_API_KEY") and v]
    if not keys:
        sys.exit("[error] no CONGRESS_API_KEY* set in .env")
    return keys


def main() -> None:
    entries = json.loads(WATCHLIST.read_text())
    svc = CongressService(api_key=_load_api_keys())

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
        (OUTPUT_DIR / f"{bill['id']}.json").write_text(json.dumps(bill, indent=2))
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
