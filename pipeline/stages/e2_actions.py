"""Stage E2: gather what the executive actually DID in office — the ledger's "do" side.

Two sources, because the instrument varies by promise:
  - Federal Register — executive orders, proclamations, memoranda, notices, determinations
  - Congress.gov    — legislation signed into law

A ledger built on the Federal Register alone would be wrong in a specific, predictable way:
promises delivered through legislation ("no tax on tips", "large tax cuts for workers") would
find no matching order and score `no_action_found`.

Actions are filtered to `term_start` onwards. Together with the promise side's election-date
cutoff this enforces the temporal rule — `promise_date < term_start <= action_date` — which
buys real precision for free, with no model call.

Cached to disk like E1: fetching is the slow half, framing and adjudication read the cache.

Run:
    python pipeline/run_executive.py actions
    python pipeline/run_executive.py actions --force
"""

import json
from datetime import date, datetime, timezone
from pathlib import Path

from services.executive.models import Executive
from services.executive.sources.congress_actions import fetch_laws
from services.executive.sources.federal_register import fetch_actions
from services.executive.sources.http import PoliteSession

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e2_actions"
EXECUTIVES = Path(__file__).parent.parent / "executives.json"

# E2 collects METADATA only — full text is fetched per-candidate at adjudication time, because
# federalregister.gov blocks bulk full-text scraping (and serves the block page as HTTP 200).
# See `federal_register.fetch_actions` for the reasoning.
MIN_EXPECTED_ACTIONS = 100


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    executives = [Executive(**e) for e in json.loads(EXECUTIVES.read_text())]
    print(f"\n{'='*70}\nE2: actions in office — {len(executives)} executive(s)\n{'='*70}")

    for ex in executives:
        out = output_path(ex.slug)
        if out.exists() and not force:
            cached = json.loads(out.read_text())
            print(f"  [{ex.slug}] cached: {len(cached['actions'])} actions "
                  f"(fetched {cached['fetched_at'][:10]}) — use --force to refetch")
            continue

        since = date.fromisoformat(ex.term_start)
        print(f"\n  [{ex.slug}] {ex.name} — actions from {ex.term_start}")

        session = PoliteSession(crawl_delay=0.2, retries=4)
        president = ex.adapter_config.get("fr_president_slug", "donald-trump")

        fr_actions, fr_failed = fetch_actions(session, president=president, since=since,
                                              with_text=False)
        print(f"    federal register : {len(fr_actions)}")

        congress = ex.adapter_config.get("congress")
        law_actions: list = []
        law_failed: list = []
        if congress:
            law_actions, law_failed = fetch_laws(session, congress=congress, since=since)
            missing = len(law_failed)
            print(f"    signed laws      : {len(law_actions)}"
                  + (f"  ({missing} without a CRS summary)" if missing else ""))

        actions = fr_actions + law_actions
        _check(fr_actions, fr_failed)

        by_instrument: dict[str, int] = {}
        for a in actions:
            by_instrument[a.instrument] = by_instrument.get(a.instrument, 0) + 1

        payload = {
            "executive": ex.model_dump(),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "counts": {
                "total": len(actions),
                "by_instrument": by_instrument,
                "total_chars": sum(len(a.text) for a in actions),
            },
            "failures": {"federal_register_text": fr_failed,
                         "law_summaries": law_failed if congress else []},
            "actions": [a.model_dump() for a in actions],
        }
        out.write_text(json.dumps(payload, indent=2))

        for inst, n in sorted(by_instrument.items(), key=lambda x: -x[1]):
            print(f"      {inst:22} {n:4}")
        if fr_failed:
            print(f"    ! full text failed for {len(fr_failed)} — {fr_failed[:3]}")
        print(f"    → {out}")


def _check(fr_actions: list, fr_failed: list[str]) -> None:
    """A thin action corpus makes every promise look broken, so fail loud instead."""
    if len(fr_actions) < MIN_EXPECTED_ACTIONS:
        raise RuntimeError(
            f"federal register returned only {len(fr_actions)} actions "
            f"(expected >{MIN_EXPECTED_ACTIONS}). Every promise would read as "
            "'no action found' — refusing to build a ledger on that."
        )
    if fr_failed:
        raise RuntimeError(f"federal register: {len(fr_failed)} documents failed: {fr_failed[:5]}")
