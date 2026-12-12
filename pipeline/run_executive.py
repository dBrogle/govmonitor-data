"""Executive promise-ledger pipeline runner.

DELIBERATELY SEPARATE from `run.py`. The congressional pipeline is organised around a list of
candidates and its stages all take one; the executive ledger is organised around a list of
executives and shares none of that state. Keeping two runners means the executive stages can
never accidentally depend on `candidates.json`, and the congressional menu never grows entries
that don't apply to it.

Run from the data/ directory:
    python pipeline/run_executive.py                     # run all stages
    python pipeline/run_executive.py campaign_corpus     # one stage
    python pipeline/run_executive.py --force campaign_corpus

Stages (in order):
    e1. campaign_corpus — pre-election promises + speeches (no LLM)
    e2. actions         — executive orders, proclamations, signed laws (no LLM)
    e3. extract         — frame promise seeds into commitments (cheap LLM)
    e4. select          — gate (grok), merge, corroborate, rank, cap at 30
    e5. frame_actions   — frame actions into the promise vocabulary (cheap LLM)
    e6. link            — shortlist candidate actions per promise (no LLM)
    e7. adjudicate      — judge each promise kept/broken (grok)
    e9. publish         — assemble the web payload for the app (no LLM)
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from services.executive import budget
from services.executive.budget import BudgetExceeded
from pipeline.stages import (
    e1_campaign_corpus, e2_actions, e3_extract, e4_select, e5_frame_actions, e6_link,
    e7_adjudicate, e9_publish,
)
from pipeline.stages._freshness import downstream_of, stale_stages

PIPELINE_DIR = Path(__file__).parent

STAGES = {
    "campaign_corpus": ("Pre-election promises & speeches", e1_campaign_corpus),
    "actions": ("Executive orders, proclamations & signed laws", e2_actions),
    "extract": ("Frame promise seeds into commitments", e3_extract),
    "select": ("Gate, merge, corroborate, rank, cap the ledger", e4_select),
    "frame_actions": ("Frame actions into the promise vocabulary", e5_frame_actions),
    "link": ("Shortlist candidate actions per promise", e6_link),
    "adjudicate": ("Judge each promise kept or broken", e7_adjudicate),
    "publish": ("Assemble the web payload", e9_publish),
}
STAGE_ORDER = ["campaign_corpus", "actions", "extract", "select", "frame_actions", "link",
               "adjudicate", "publish"]


def load_config() -> dict:
    path = PIPELINE_DIR / "config_executive.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    config["_openrouter_api_key"] = os.getenv("OPENROUTER_API_KEY")
    return config


def main():
    parser = argparse.ArgumentParser(
        description="Run the watchgov executive promise-ledger pipeline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("stages", nargs="*", default=[],
                        help="Stages to run (default: all). Options: " + ", ".join(STAGE_ORDER))
    parser.add_argument("--force", action="store_true",
                        help="Re-run stages even if output already exists (re-scrapes).")
    parser.add_argument("--from", dest="from_stage", metavar="STAGE",
                        help="Run STAGE and every stage after it, forced. Re-running one stage "
                             "invalidates everything downstream, and doing that by hand is how "
                             "a payload ends up mixing vintages.")
    args = parser.parse_args()

    for s in args.stages:
        if s not in STAGE_ORDER:
            parser.error(f"Unknown stage '{s}'. Options: {', '.join(STAGE_ORDER)}")

    config = load_config()

    if args.from_stage:
        if args.from_stage not in STAGE_ORDER:
            parser.error(f"Unknown stage '{args.from_stage}'. Options: {', '.join(STAGE_ORDER)}")
        stages_to_run = downstream_of(args.from_stage, STAGE_ORDER)
        args.force = True
    else:
        stages_to_run = args.stages or list(STAGE_ORDER)

    # Warn about outputs older than the stages they were derived from. Not fatal: re-running a
    # single stage deliberately is normal. But it must never be SILENT, because the result
    # renders perfectly while the reasoning no longer matches the promise it describes.
    stale = [(s, deps) for s, deps in stale_stages(STAGE_ORDER) if s not in stages_to_run]
    if stale:
        print(f"\n{'!' * 60}")
        print("  STALE OUTPUTS — these were built before their inputs changed:")
        for stage, deps in stale:
            print(f"    {stage:16} older than {', '.join(deps)}")
        print(f"  Re-run with: python pipeline/run_executive.py --from {stale[0][0]}")
        print(f"{'!' * 60}")

    # One ceiling for the whole run, enforced inside `llm.call_structured`. Set it before any
    # stage constructs a model, or early calls escape the accounting.
    ceiling = config.get("max_run_usd")
    budget.configure(ceiling)

    print(f"\n{'═' * 60}")
    print(f"  watchgov — executive promise ledger")
    print(f"  Stages: {', '.join(stages_to_run)}")
    print(f"  Force: {args.force}")
    print(f"  Spend ceiling: " + (f"${ceiling:.2f}" if ceiling else "none"))
    print(f"{'═' * 60}")

    try:
        for name in STAGE_ORDER:
            if name not in stages_to_run:
                continue
            desc, module = STAGES[name]
            print(f"\n{'─' * 60}\n  Stage: {name} — {desc}\n{'─' * 60}")
            module.run(config, force=args.force)
    except BudgetExceeded as e:
        # Report spend on the way out. A run that stops on cost should say what it cost.
        print(f"\n{'!' * 60}\n  BUDGET STOP: {e}\n  Spent: {budget.summary()}\n{'!' * 60}\n")
        raise SystemExit(2)

    print(f"\n{'═' * 60}\n  Ledger pipeline complete.")
    print(f"  Spend: {budget.summary()}\n{'═' * 60}\n")


if __name__ == "__main__":
    main()
