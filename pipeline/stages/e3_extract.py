"""Stage E3: turn each promise seed into a `CommitmentFrame`.

Runs on the CHEAP model, because this is linguistic work — "is this a commitment to a future
act, and what act, on what, by when". The politically consequential calls happen later: E4's
gate on which promises reach the ledger, and E7's kept/broken adjudication, both on grok.

The frame's whole purpose is bridging the measured vocabulary gap: the Federal Register finds
the right order at rank 1 for "national energy emergency" and nothing for "drill baby drill",
the same act. E3 is where "drill baby drill" becomes "domestic oil and gas production".

Only SEEDS are framed here. Speeches are corroboration and are handled in E4 — they never
introduce a ledger row.

Run:
    python pipeline/run_executive.py extract
    python pipeline/run_executive.py extract --force
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from services.executive.extract import frame_statement
from services.executive.models import Statement
from services.executive import budget
from services.llm.openrouter import OpenRouterService

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e3_frames"
CORPUS_DIR = Path(__file__).parent.parent / "output" / "e1_campaign_corpus"

DEFAULT_PARALLEL = 12

# A run where most seeds come back "not a commitment" means the prompt or the corpus broke,
# not that the campaign made no promises. Fail loud rather than ship a two-row ledger.
MIN_COMMITMENT_RATE = 0.40


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    corpus_files = sorted(CORPUS_DIR.glob("*.json"))
    if not corpus_files:
        raise RuntimeError("no campaign corpus found — run `campaign_corpus` first")

    model = config.get("cheap_llm_model", "google/gemini-2.5-flash-lite")
    parallel = config.get("extract_parallel", DEFAULT_PARALLEL)
    print(f"\n{'='*70}\nE3: framing promise seeds — model={model}\n{'='*70}")

    for corpus_file in corpus_files:
        slug = corpus_file.stem
        out = output_path(slug)
        if out.exists() and not force:
            cached = json.loads(out.read_text())
            print(f"  [{slug}] cached: {len(cached['frames'])} frames — use --force to re-run")
            continue

        corpus = json.loads(corpus_file.read_text())
        seeds = [Statement(**s) for s in corpus["statements"] if s["kind"] == "promise_seed"]
        print(f"\n  [{slug}] framing {len(seeds)} seeds ({parallel} parallel)")

        llm = OpenRouterService(api_key=os.getenv("OPENROUTER_API_KEY"), model=model,
                                temperature=0.0)
        budget.track(llm)

        framed = []
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = {pool.submit(frame_statement, llm, s): s for s in seeds}
            for i, fut in enumerate(as_completed(futures), 1):
                framed.append(fut.result())
                if i % 20 == 0:
                    print(f"    {i}/{len(seeds)}  (${_spend(llm):.4f})")

        commitments = [f for f in framed if f.frame]
        _check(commitments, seeds)

        by_domain: dict[str, int] = {}
        by_instrument: dict[str, int] = {}
        for f in commitments:
            by_domain[f.frame.domain.value] = by_domain.get(f.frame.domain.value, 0) + 1
            by_instrument[f.frame.instrument.value] = \
                by_instrument.get(f.frame.instrument.value, 0) + 1

        payload = {
            "executive": corpus["executive"],
            "framed_at": datetime.now(timezone.utc).isoformat(),
            # Provenance, per the reproducibility rule — every scored artifact records what
            # produced it.
            "llm_model": model,
            "temperature": 0.0,
            "counts": {
                "seeds": len(seeds),
                "commitments": len(commitments),
                "rejected": len(framed) - len(commitments),
                "with_quote": sum(1 for f in commitments if f.quote),
                "with_deadline": sum(1 for f in commitments if f.frame.deadline),
                "by_domain": by_domain,
                "by_instrument": by_instrument,
            },
            "cost_usd": round(_spend(llm), 4),
            "frames": [f.model_dump() for f in framed],
        }
        out.write_text(json.dumps(payload, indent=2, default=str))

        c = payload["counts"]
        print(f"    commitments : {c['commitments']}/{c['seeds']} "
              f"({c['rejected']} rejected as non-commitments)")
        print(f"    with quote  : {c['with_quote']}   with deadline: {c['with_deadline']}")
        print(f"    domains     : {dict(sorted(by_domain.items(), key=lambda x: -x[1])[:6])}")
        print(f"    cost        : ${payload['cost_usd']:.4f}")
        print(f"    → {out}")


def _check(commitments: list, seeds: list) -> None:
    if not seeds:
        return
    rate = len(commitments) / len(seeds)
    if rate < MIN_COMMITMENT_RATE:
        raise RuntimeError(
            f"only {len(commitments)}/{len(seeds)} seeds ({rate:.0%}) framed as commitments, "
            f"expected >{MIN_COMMITMENT_RATE:.0%}. The prompt or the corpus is broken — "
            "refusing to build a ledger from that."
        )


def _spend(llm) -> float:
    """OpenRouter's own figure when it reports one, else a token estimate."""
    if getattr(llm, "cost", 0.0):
        return llm.cost
    # gemini-2.5-flash-lite, verified live on OpenRouter (verify again before trusting).
    return llm.prompt_tokens / 1e6 * 0.10 + llm.completion_tokens / 1e6 * 0.40
