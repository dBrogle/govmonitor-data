"""Stage E9: assemble the web payload — one file per executive, ready to seed.

The ledger's data lives across four stage outputs (corpus, ledger, links, verdicts). Rather
than make the backend join them in TypeScript, this stage emits exactly what the UI needs, so
the merge logic stays in Python next to the pipeline that produced it and the backend just
stores JSON — the same shape as `pac_profiles`.

Everything a reader needs to check a claim travels with the row: his words, the dates, the
source URL, the corroborating speech quotes, and every cited government document with its
number and link.

Run:
    python pipeline/run_executive.py publish [--force]
"""

import json
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(__file__).parent.parent / "output"
OUTPUT_DIR = OUT / "e9_web"

# Reader-facing labels. Source slugs ("agenda47") mean nothing to someone who wasn't following
# the campaign, and the ledger's credibility rests on people being able to see where a promise
# came from.
SOURCE_LABEL = {
    "platform": "2024 Republican Party Platform",
    "agenda47": "Agenda47 campaign policy page",
    "app_speech": "Campaign speech",
}


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"\n{'='*70}\nE9: publishing web payload\n{'='*70}")

    for verdict_file in sorted((OUT / "e7_verdicts").glob("*.json")):
        slug = verdict_file.stem
        out = OUTPUT_DIR / f"{slug}.json"
        if out.exists() and not force:
            print(f"  [{slug}] cached — use --force to rebuild")
            continue

        verdicts = json.loads(verdict_file.read_text())
        ledger = {p["id"]: p
                  for p in json.loads((OUT / "e4_ledger" / f"{slug}.json").read_text())["ledger"]}
        links = {l["promise_id"]: l["candidates"]
                 for l in json.loads((OUT / "e6_links" / f"{slug}.json").read_text())["links"]}
        ex = verdicts["executive"]

        promises = []
        for rank, v in enumerate(verdicts["verdicts"], 1):
            p = ledger.get(v["promise_id"])
            if not p:
                continue
            quote = p.get("quote") or ""
            # Platform planks are set in ALL CAPS in the source. Shouting them on a card
            # misrepresents the register; `.capitalize()` is worse, since it lowercases the
            # rest and mangles proper nouns inside a QUOTATION. The row title already carries
            # a properly cased version of the same sentence.
            if quote.isupper():
                quote = p["title"]

            promises.append({
                "id": p["id"],
                "rank": rank,
                "title": p["title"],
                "quote": quote,
                "source": p["source"],
                "source_label": SOURCE_LABEL.get(p["source"], p["source"]),
                "source_url": p["url"],
                "said_on": p["date"],
                "deadline": p.get("deadline"),
                "domain": p["domain"],
                # Every distinct commitment bundled into this promise, and how each fared.
                # Without these a four-part promise reads as a single verdict, which is how
                # "Prevent World War Three ... and Build an Iron Dome" was once marked kept on
                # the strength of the missile shield alone.
                "components": p.get("components") or [],
                "components_met": v.get("components_met") or [],
                "components_unmet": v.get("components_unmet") or [],
                "status": v["status"],
                "confidence": v["confidence"],
                "reasoning": v["reasoning"],
                "is_negative_promise": v.get("is_negative_promise", False),
                "receipts": [
                    {"quote": r["quote"], "date": r["date"], "url": r["url"]}
                    for r in (p.get("receipts") or [])[:5]
                ],
                "speech_count": len(p.get("corroborating_speeches") or []),
                "actions": [
                    {"id": a["id"], "identifier": a.get("identifier"), "title": a["title"],
                     "date": a["date"], "url": a["url"]}
                    for a in (v.get("supporting_actions") or [])
                ],
                "contradicting": [
                    {"id": a["id"], "identifier": a.get("identifier"), "title": a["title"],
                     "date": a["date"], "url": a["url"]}
                    for a in (v.get("contradicting") or [])
                ],
                "contradiction_note": v.get("contradiction_note"),
                "candidates_considered": v.get("candidates_considered",
                                               len(links.get(p["id"], []))),
            })

        counts: dict[str, int] = {}
        for p in promises:
            counts[p["status"]] = counts.get(p["status"], 0) + 1

        payload = {
            "slug": slug,
            "executive": ex,
            "as_of": verdicts["as_of"],
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "provenance": {
                "gate_and_verdict_model": verdicts["llm_model"],
                "temperature": verdicts["temperature"],
                "confidence_floor": verdicts.get("confidence_floor"),
            },
            "counts": counts,
            "promises": promises,
        }
        out.write_text(json.dumps(payload, indent=2, default=str))
        print(f"  [{slug}] {len(promises)} promises — {counts}")
        print(f"    → {out}")
