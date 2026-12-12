"""Stage E5: frame every action in office into the same vocabulary as the promises.

This completes the bridge across the measured vocabulary gap. A promise says "drill baby
drill"; the record says "Declaring a National Energy Emergency". Framed, both become
`energy / domestic oil and gas production`, and E6 can match them with a structured filter and
plain lexical search — no vector store, no per-pair model call.

Cheap model: mapping a title onto a controlled vocabulary is linguistic work.

Run:
    python pipeline/run_executive.py frame_actions [--force]
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from services.executive.frame_actions import frame_action
from services.executive.models import Action
from services.executive import budget
from services.llm.openrouter import OpenRouterService

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e5_action_frames"
ACTIONS_DIR = Path(__file__).parent.parent / "output" / "e2_actions"

DEFAULT_PARALLEL = 20
MAX_FAILURE_RATE = 0.05


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    model = config.get("cheap_llm_model", "google/gemini-2.5-flash-lite")
    parallel = config.get("frame_actions_parallel", DEFAULT_PARALLEL)
    print(f"\n{'='*70}\nE5: framing actions — model={model}\n{'='*70}")

    for actions_file in sorted(ACTIONS_DIR.glob("*.json")):
        slug = actions_file.stem
        out = output_path(slug)
        if out.exists() and not force:
            cached = json.loads(out.read_text())
            print(f"  [{slug}] cached: {len(cached['frames'])} frames — use --force to re-run")
            continue

        data = json.loads(actions_file.read_text())
        actions = [Action(**a) for a in data["actions"]]
        print(f"\n  [{slug}] framing {len(actions)} actions ({parallel} parallel)")

        llm = OpenRouterService(api_key=os.getenv("OPENROUTER_API_KEY"), model=model,
                                temperature=0.0)
        budget.track(llm)
        framed = []
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = [pool.submit(frame_action, llm, a) for a in actions]
            for i, fut in enumerate(as_completed(futures), 1):
                framed.append(fut.result())
                if i % 150 == 0:
                    print(f"    {i}/{len(actions)}  (${_spend(llm):.4f})")

        failed = [f for f in framed if f["frame"] is None]
        substantive = [f for f in framed if f["frame"] and f["substantive"]]
        _check(failed, framed)

        by_domain: dict[str, int] = {}
        for f in substantive:
            d = f["frame"]["domain"]
            by_domain[d] = by_domain.get(d, 0) + 1

        payload = {
            "executive": data["executive"],
            "framed_at": datetime.now(timezone.utc).isoformat(),
            "llm_model": model, "temperature": 0.0,
            "counts": {
                "actions": len(actions), "framed": len(framed) - len(failed),
                "substantive": len(substantive),
                # Ceremonial acts (commemorative proclamations, observance months) are real but
                # carry no policy content. Kept, flagged, and skipped by the linker — dropping
                # them here would lose the record of what he actually signed.
                "ceremonial": len(framed) - len(failed) - len(substantive),
                "failed": len(failed),
                "by_domain": dict(sorted(by_domain.items(), key=lambda x: -x[1])),
            },
            "cost_usd": round(_spend(llm), 4),
            "frames": framed,
        }
        out.write_text(json.dumps(payload, indent=2, default=str))

        c = payload["counts"]
        print(f"    substantive : {c['substantive']}  (ceremonial: {c['ceremonial']}, "
              f"failed: {c['failed']})")
        print(f"    domains     : {dict(list(c['by_domain'].items())[:6])}")
        print(f"    cost        : ${payload['cost_usd']:.4f}")
        print(f"    → {out}")


def _check(failed: list, framed: list) -> None:
    if framed and len(failed) / len(framed) > MAX_FAILURE_RATE:
        raise RuntimeError(
            f"{len(failed)}/{len(framed)} actions failed to frame "
            f"(>{MAX_FAILURE_RATE:.0%}). An unframed action is invisible to the linker, so a "
            "promise he kept could read as 'no action found'."
        )


def _spend(llm) -> float:
    if getattr(llm, "cost", 0.0):
        return llm.cost
    return llm.prompt_tokens / 1e6 * 0.10 + llm.completion_tokens / 1e6 * 0.40
