"""One-time backfill: fetch the full text of EVERY collected action, not just the shortlisted few.

WHY. E2 collects Federal Register actions as metadata only, so every one of the 588 executive
orders entered E6's retrieval carrying just its TITLE — a few words — while the 105 laws
carried CRS summaries averaging 4,345 characters. Retrieval was therefore scoring two corpora
on wildly different amounts of evidence, and the orders lost every close call.

That asymmetry has a measured cost. "Cancel the Electric Vehicle Mandate" scored
`no_action_found` against a 3-document shortlist, while EO 14154 "Unleashing American Energy"
— which revokes the EV mandate in its text — sat in the corpus unretrieved. Its title shares
no words with the promise, and there was no body text to bridge the gap. This is the same
vocabulary gap measured at the very start of this project ("drill baby drill" vs "national
energy emergency"), reappearing because only one side of the corpus had a body.

Text goes into the existing `action_text` cache rather than into e2_actions.json, so E2 stays
metadata-only (a deliberate decision — federalregister.gov blocks bulk scraping and serves
the block page as HTTP 200) and the cache E7 already uses is simply filled ahead of time.

Run:
    python scripts/backfill_action_text.py            # all executives
Re-running is cheap: anything already cached, including a known-blocked document, is skipped.
"""

import glob
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from services.executive import action_text
from services.executive.sources.federal_register import fetch_text
from services.executive.sources.http import PoliteSession

CRAWL_DELAY = 3.0       # federalregister.gov is strict; this is the rate E7 already uses.
ACTIONS_GLOB = "pipeline/output/e2_actions/*.json"


def main() -> int:
    root = Path(__file__).parent.parent
    files = sorted(glob.glob(str(root / ACTIONS_GLOB)))
    if not files:
        print("no e2_actions output — run `python pipeline/run_executive.py actions` first")
        return 1

    for f in files:
        actions = json.loads(Path(f).read_text())["actions"]
        # Only documents with a text url and nothing cached yet. Laws already carry their CRS
        # summary in `text`, so they need no fetch.
        todo = [a for a in actions
                if a.get("text_url") and action_text.get(a["id"]) is None]
        cached = sum(1 for a in actions if action_text.get(a["id"]) is not None)
        print(f"\n{Path(f).stem}: {len(actions)} actions — {cached} cached, {len(todo)} to fetch")
        if todo:
            print(f"  ~{len(todo) * CRAWL_DELAY / 60:.0f} min at a {CRAWL_DELAY}s crawl delay")

        session = PoliteSession(crawl_delay=CRAWL_DELAY, retries=3)
        ok = blocked = 0
        for i, a in enumerate(todo, 1):
            try:
                text = fetch_text(session, a["text_url"])
            except Exception as e:
                # A blocked or missing document is cached as a miss so it is never retried.
                # Fetching is the slowest thing here; retrying known failures every run is the
                # one cost worth designing out.
                action_text.put_miss(a["id"])
                blocked += 1
                if blocked <= 3:
                    print(f"    [{a['id']}] {type(e).__name__}: {str(e)[:70]}")
            else:
                action_text.put(a["id"], text or "")
                ok += 1 if text else 0
                blocked += 0 if text else 1
            if i % 25 == 0:
                print(f"    {i}/{len(todo)}  ok={ok} blocked={blocked}")
        print(f"  done: {ok} fetched, {blocked} unavailable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
