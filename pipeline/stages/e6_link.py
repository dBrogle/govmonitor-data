"""Stage E6: shortlist candidate actions for each ledger promise. No model runs here.

The payoff for framing both sides into one vocabulary: retrieval is a structured filter plus
lexical overlap — instant, free, and auditable. A reader can see exactly why an action was
shortlisted for a promise, which matters because these shortlists become the evidence base for
a public verdict.

A shortlist is not a verdict. E7 decides whether any candidate actually fulfils the promise,
and is explicitly allowed to answer "none of them".

Run:
    python pipeline/run_executive.py link [--force]
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from services.executive import action_text
from services.executive.link import build_weights, candidates_for

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e6_links"
LEDGER_DIR = Path(__file__).parent.parent / "output" / "e4_ledger"
ACTIONS_DIR = Path(__file__).parent.parent / "output" / "e2_actions"
FRAMES_DIR = Path(__file__).parent.parent / "output" / "e5_action_frames"


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    top_k = config.get("link_top_k", 8)
    print(f"\n{'='*70}\nE6: linking promises to candidate actions (top {top_k})\n{'='*70}")

    for ledger_file in sorted(LEDGER_DIR.glob("*.json")):
        slug = ledger_file.stem
        out = output_path(slug)
        if out.exists() and not force:
            print(f"  [{slug}] cached — use --force to re-run")
            continue

        ledger = json.loads(ledger_file.read_text())
        actions = {a["id"]: a
                   for a in json.loads((ACTIONS_DIR / f"{slug}.json").read_text())["actions"]}

        # Hydrate executive-order text from the on-disk cache before scoring.
        #
        # E2 stays metadata-only on purpose (federalregister.gov blocks bulk scraping and
        # serves the block page as HTTP 200), which meant every order reached retrieval
        # carrying only its title — a few words — while laws carried CRS summaries averaging
        # 4,345 characters. Retrieval was scoring two corpora on unequal evidence and the
        # orders lost the close calls: "Cancel the Electric Vehicle Mandate" found nothing
        # while EO 14154, whose text revokes that mandate, sat unretrieved because its title
        # shares no word with the promise.
        #
        # Populate the cache with `scripts/backfill_action_text.py`. Missing text is not an
        # error — it degrades to the previous title-only behaviour for that document.
        hydrated = 0
        for a in actions.values():
            if not a.get("text"):
                cached = action_text.get(a["id"])
                if cached:
                    a["text"] = cached
                    hydrated += 1
        frames = json.loads((FRAMES_DIR / f"{slug}.json").read_text())["frames"]
        entries = [
            {"action": actions[f["action_id"]], "frame": f["frame"],
             "substantive": f["substantive"]}
            for f in frames if f["frame"] and f["action_id"] in actions
        ]
        term_start = ledger["executive"]["term_start"]
        # Inverse document frequency over the action corpus, built once: it is what stops a
        # 168k-character omnibus summary matching every promise on generic vocabulary.
        weights = build_weights(entries)
        print(f"\n  [{slug}] {len(ledger['ledger'])} promises x "
              f"{sum(1 for e in entries if e['substantive'])} substantive actions"
              f" ({hydrated} with cached full text)")

        links = []
        for promise in ledger["ledger"]:
            cands = candidates_for(promise, entries, term_start, top_k=top_k,
                                   weights=weights)
            links.append({"promise_id": promise["id"], "title": promise["title"],
                          "candidates": cands})

        empty = [l for l in links if not l["candidates"]]
        payload = {
            "executive": ledger["executive"],
            "linked_at": datetime.now(timezone.utc).isoformat(),
            "top_k": top_k,
            "counts": {
                "promises": len(links),
                "with_candidates": len(links) - len(empty),
                # NOT a failure: a promise with no candidate is a real finding that E7 will
                # record as `no_action_found` — which is never reported as "broken".
                "without_candidates": len(empty),
                "mean_candidates": round(
                    sum(len(l["candidates"]) for l in links) / max(1, len(links)), 1),
            },
            "links": links,
        }
        out.write_text(json.dumps(payload, indent=2, default=str))

        c = payload["counts"]
        print(f"    with candidates : {c['with_candidates']}/{c['promises']} "
              f"(mean {c['mean_candidates']} each)")
        if empty:
            print(f"    no candidates   : {len(empty)} -> "
                  f"{[l['title'][:36] for l in empty[:3]]}")
        print(f"    → {out}")
