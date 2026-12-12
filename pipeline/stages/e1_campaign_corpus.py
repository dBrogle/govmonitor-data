"""Stage E1: gather the campaign corpus — what the executive promised BEFORE taking office.

Three sources, two roles:
  - 2024 Republican Party Platform (20 promises) and Agenda47 (~68 pages) are **seeds**: the
    campaign's own pre-written commitments. These define the ledger's rows.
  - APP campaign speeches are **corroboration only**: they never introduce a row, they back
    one up and supply a verbatim spoken receipt.

Seeding rather than clustering rally transcripts is the central design choice (see
PROMISE_LEDGER_PLAN.md §5). It removes the clustering-threshold knob entirely, keeps row
titles punchy, and — the part that matters most — guarantees every promise on the ledger is
phrased in *his own campaign's words* rather than an LLM's paraphrase of them.

The corpus is CACHED to disk, like `s6_corpus`. Scraping is the slow, fragile, rate-limited
half; everything downstream (framing, corroboration, adjudication) reads the cache. Re-running
the ledger must never re-scrape archive.org or APP.

Run:
    python pipeline/run.py campaign_corpus
    python pipeline/run.py campaign_corpus --force        # re-scrape ignoring the cache
"""

import json
from datetime import date, datetime, timezone
from pathlib import Path

from services.executive.models import Executive
from services.executive.sources import agenda47
from services.executive.sources.federal import FederalExecutiveAdapter

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e1_campaign_corpus"
EXECUTIVES = Path(__file__).parent.parent / "executives.json"

ADAPTERS = {"federal": FederalExecutiveAdapter}

# If more than this share of Agenda47 pages fail to come back, the run is not trustworthy.
# s6 shipped 91%-missing stated positions because an unreachable site and an empty one looked
# identical; that must not happen again, so a thin corpus fails the stage instead of
# silently producing a thin ledger.
MAX_SEED_FAILURE_RATE = 0.20
MIN_PLATFORM_PROMISES = 20


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def load_executives() -> list[Executive]:
    return [Executive(**e) for e in json.loads(EXECUTIVES.read_text())]


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    executives = load_executives()
    print(f"\n{'='*70}\nE1: campaign corpus — {len(executives)} executive(s)\n{'='*70}")

    for ex in executives:
        out = output_path(ex.slug)
        if out.exists() and not force:
            cached = json.loads(out.read_text())
            print(f"  [{ex.slug}] cached: {len(cached['statements'])} statements "
                  f"(fetched {cached['fetched_at'][:10]}) — use --force to re-scrape")
            continue

        print(f"\n  [{ex.slug}] {ex.name} — promises before {ex.election_date}")
        adapter_cls = ADAPTERS.get(ex.adapter)
        if adapter_cls is None:
            raise RuntimeError(f"unknown adapter {ex.adapter!r} for {ex.slug}")
        adapter = adapter_cls(**ex.adapter_config)

        statements = list(adapter.list_promises(date.fromisoformat(ex.election_date)))
        _check(statements, adapter.failures)

        seeds = [s for s in statements if s.kind == "promise_seed"]
        speeches = [s for s in statements if s.kind == "speech"]
        by_source: dict[str, int] = {}
        for s in statements:
            by_source[s.source] = by_source.get(s.source, 0) + 1

        payload = {
            "executive": ex.model_dump(),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "counts": {
                "seeds": len(seeds),
                "speeches": len(speeches),
                "by_source": by_source,
                "total_chars": sum(len(s.text) for s in statements),
            },
            "failures": adapter.failures,
            "statements": [s.model_dump() for s in statements],
        }
        out.write_text(json.dumps(payload, indent=2))

        print(f"    seeds    : {len(seeds)}  ({by_source.get('platform',0)} platform, "
              f"{by_source.get('agenda47',0)} agenda47)")
        print(f"    speeches : {len(speeches)}")
        print(f"    corpus   : {payload['counts']['total_chars']:,} chars")
        for src, skips in adapter.failures.items():
            if not skips:
                continue
            hard = {s: w for s, w in skips.items() if w in agenda47.FETCH_FAILURES}
            soft = len(skips) - len(hard)
            if hard:
                print(f"    ! {src}: {len(hard)} unreachable — {list(hard)[:3]}")
            if soft:
                print(f"      {src}: {soft} skipped (no text — video-only posts)")
        print(f"    → {out}")


def _check(statements: list, failures: dict[str, dict[str, str]]) -> None:
    """Fail loud on a thin corpus rather than quietly shipping a thin ledger."""
    platform_n = sum(1 for s in statements if s.source == "platform")
    if platform_n < MIN_PLATFORM_PROMISES:
        raise RuntimeError(
            f"platform yielded {platform_n} promises, expected {MIN_PLATFORM_PROMISES} — "
            "the APP transcription has probably changed shape"
        )

    # Only genuine FETCH failures count. A video-only post with no prose is not a page we
    # failed to read, and counting it would either mask real archive.org throttling or fail a
    # perfectly good run because the campaign published videos.
    skipped = failures.get("agenda47", {})
    unreachable = [s for s, why in skipped.items() if why in agenda47.FETCH_FAILURES]
    seeds_ok = sum(1 for s in statements if s.source == "agenda47")
    total = seeds_ok + len(unreachable)
    if total and len(unreachable) / total > MAX_SEED_FAILURE_RATE:
        raise RuntimeError(
            f"agenda47: {len(unreachable)}/{total} pages unreachable "
            f"(>{MAX_SEED_FAILURE_RATE:.0%}) — archive.org is likely throttling. "
            "Re-run later rather than building a ledger on a partial seed set."
        )
