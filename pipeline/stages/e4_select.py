"""Stage E4: choose the ~30 promises that make the ledger, and gather their receipts.

Four steps, in the order that spends the least:

  1. GATE (grok)   — can this promise be judged kept/broken against the public record at all?
                     On grok, not the cheap model: deciding which promises appear on a
                     "kept vs. broken" ledger is editorially consequential, and a model that
                     quietly dropped the ones he broke would be bias, not a saving.
  2. MERGE (none)  — collapse promises that state the same commitment.
  3. CORROBORATE   — find rally/debate lines that restate each promise. Lexical scoring
     (cheap)        nominates; a cheap model confirms. Raw lexical hits are a BAD ranking
                     signal on their own: the vague "Rebuilding America's Depleted Military"
                     drew 217 hits of pure boilerplate, the precise "No tax on tips" drew few
                     exact ones.
  4. RANK + CAP    — pure arithmetic, so a reader can recompute it by hand.
     (none)

Speeches corroborate; they never introduce a row. Promises that clear the gate but lose on
rank are written to an orphan log rather than dropped silently, so "what did we leave out" is
a thing we can read instead of guess.

Run:
    python pipeline/run_executive.py select
    python pipeline/run_executive.py select --force
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from services.executive.corroborate import PromiseIndex, nominate, verify
from services.executive.gate import gate_promise
from services.executive.models import Statement
from services.executive.select import merge_duplicates, rank, summarize
from services.executive import budget
from services.llm.openrouter import OpenRouterService

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e4_ledger"
CORPUS_DIR = Path(__file__).parent.parent / "output" / "e1_campaign_corpus"
FRAMES_DIR = Path(__file__).parent.parent / "output" / "e3_frames"

DEFAULT_CAP = 30
GATE_PARALLEL = 8
VERIFY_PARALLEL = 12

# If the gate rejects nearly everything, the prompt or the corpus is broken — a two-row ledger
# is worse than a loud failure.
MIN_GATE_PASS_RATE = 0.30


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cap = config.get("ledger_cap", DEFAULT_CAP)
    gate_model = config.get("llm_model", "x-ai/grok-4.3")
    cheap_model = config.get("cheap_llm_model", "google/gemini-2.5-flash-lite")

    print(f"\n{'='*70}\nE4: selecting the ledger — cap={cap}\n"
          f"    gate={gate_model}  corroboration={cheap_model}\n{'='*70}")

    for frames_file in sorted(FRAMES_DIR.glob("*.json")):
        slug = frames_file.stem
        out = output_path(slug)
        if out.exists() and not force:
            cached = json.loads(out.read_text())
            print(f"  [{slug}] cached: {len(cached['ledger'])} rows — use --force to re-run")
            continue

        corpus = json.loads((CORPUS_DIR / f"{slug}.json").read_text())
        by_id = {s["id"]: s for s in corpus["statements"]}
        frames = json.loads(frames_file.read_text())

        candidates = []
        for f in frames["frames"]:
            if not f["frame"]:
                continue
            st, fr = by_id[f["statement_id"]], f["frame"]
            candidates.append({
                "id": f["statement_id"], "source": st["source"], "title": st["title"],
                "date": st["date"], "url": st["url"], "quote": f["quote"],
                "object": fr["object"], "domain": fr["domain"],
                "instrument": fr["instrument"], "deadline": fr["deadline"],
                "specificity": fr["specificity"],
                # The distinct commitments bundled into this promise. The frame describes only
                # the largest; these are what E7 must judge, all of them.
                "components": f.get("components") or [],
            })
        print(f"\n  [{slug}] {len(candidates)} framed commitments")

        # ── 1. gate (grok) ────────────────────────────────────────────────
        grok = OpenRouterService(api_key=os.getenv("OPENROUTER_API_KEY"), model=gate_model,
                                 temperature=0.0)
        budget.track(grok)
        print(f"    gating on {gate_model} ...")
        with ThreadPoolExecutor(max_workers=GATE_PARALLEL) as pool:
            futures = {
                pool.submit(gate_promise, grok, c["title"], c["object"],
                            c["instrument"], c["quote"]): c
                for c in candidates
            }
            fatal: Exception | None = None
            for fut in as_completed(futures):
                c = futures[fut]
                try:
                    v = fut.result()
                except Exception as e:      # terminal: no credit, bad key, model gone
                    fatal, v = fatal or e, None
                c["gate"] = v.model_dump() if v else None
            if fatal is not None:
                # Say what actually went wrong. "The gate is unreliable" sent us hunting for a
                # concurrency bug when the account had simply run out of credit.
                raise RuntimeError(
                    f"gate aborted — the LLM API refused the request: {fatal}"
                ) from fatal

        ungated = [c for c in candidates if c["gate"] is None]
        checkable = [c for c in candidates if c["gate"] and c["gate"]["checkable"]]
        for c in checkable:
            # The gate is the authority on specificity; E3's cheap score was only a hint.
            c["specificity"] = c["gate"]["specificity"]
        _check_gate(checkable, candidates, ungated)
        print(f"    checkable: {len(checkable)}/{len(candidates)}"
              + (f"  ({len(ungated)} gate calls failed)" if ungated else ""))

        # ── 2. merge ──────────────────────────────────────────────────────
        merged = merge_duplicates(checkable)
        print(f"    after merge: {len(merged)} rows "
              f"({sum(1 for m in merged if m['merged_from'])} absorbed a duplicate)")

        # ── 3. corroborate (cheap) ────────────────────────────────────────
        speeches = [Statement(**s) for s in corpus["statements"] if s["kind"] == "speech"]
        index = PromiseIndex([
            (m["id"], f"{m['title']} {m['object']} {m.get('quote') or ''}") for m in merged
        ])
        shortlists = nominate(index, speeches)
        cheap = OpenRouterService(api_key=os.getenv("OPENROUTER_API_KEY"), model=cheap_model,
                                  temperature=0.0)
        budget.track(cheap)
        print(f"    verifying speech corroboration for {len(shortlists)} promises ...")

        by_pid = {m["id"]: m for m in merged}
        with ThreadPoolExecutor(max_workers=VERIFY_PARALLEL) as pool:
            futures = {}
            for pid, rows in shortlists.items():
                if pid not in by_pid:
                    continue
                m = by_pid[pid]
                futures[pool.submit(verify, cheap, m["title"], m["object"],
                                    [s for _, s in rows])] = pid
            for fut in as_completed(futures):
                pid = futures[fut]
                rows = shortlists[pid]
                confirmed = [rows[i] for i in fut.result()]
                by_pid[pid]["receipts"] = [
                    {"speech_id": sid, "quote": sentence,
                     "url": by_id[sid]["url"], "date": by_id[sid]["date"]}
                    for sid, sentence in confirmed
                ]
                by_pid[pid]["corroborating_speeches"] = sorted({sid for sid, _ in confirmed})

        for m in merged:
            m.setdefault("receipts", [])
            m.setdefault("corroborating_speeches", [])

        # ── 4. rank + cap ─────────────────────────────────────────────────
        ranked = rank(merged)
        ledger, orphans = ranked[:cap], ranked[cap:]

        payload = {
            "executive": corpus["executive"],
            "selected_at": datetime.now(timezone.utc).isoformat(),
            "gate_model": gate_model, "corroboration_model": cheap_model, "temperature": 0.0,
            "cap": cap,
            "counts": {
                "framed": len(candidates), "checkable": len(checkable),
                "after_merge": len(merged), "ledger": len(ledger), "orphans": len(orphans),
                **summarize(ledger),
            },
            "cost_usd": {"gate": round(_spend(grok, gate_model), 4),
                         "corroboration": round(_spend(cheap, cheap_model), 4)},
            "ledger": ledger,
            # Not dropped silently: these cleared the gate but lost on rank. Reading this list
            # is how we find out whether the cap is costing us anything real.
            "below_cap": orphans,
            "rejected_by_gate": [
                {"id": c["id"], "title": c["title"],
                 "why": (c["gate"] or {}).get("why", "gate call failed")}
                for c in candidates if not (c["gate"] and c["gate"]["checkable"])
            ],
        }
        out.write_text(json.dumps(payload, indent=2, default=str))

        cst = payload["cost_usd"]
        print(f"    ledger: {len(ledger)} rows | below cap: {len(orphans)}")
        print(f"    with speech receipts: {payload['counts']['with_speech_corroboration']}")
        print(f"    cost: gate ${cst['gate']:.4f} + corroboration ${cst['corroboration']:.4f}")
        print(f"    → {out}")


def _check_gate(checkable: list, candidates: list, ungated: list) -> None:
    if ungated and len(ungated) / max(1, len(candidates)) > 0.10:
        raise RuntimeError(
            f"{len(ungated)}/{len(candidates)} gate calls failed — refusing to select a "
            "ledger while the gate is unreliable."
        )
    rate = len(checkable) / max(1, len(candidates))
    if rate < MIN_GATE_PASS_RATE:
        raise RuntimeError(
            f"gate passed only {len(checkable)}/{len(candidates)} ({rate:.0%}), expected "
            f">{MIN_GATE_PASS_RATE:.0%}. The prompt or the corpus is broken."
        )


# Live OpenRouter rates, verified 2026-09-07. Used only when OpenRouter reports no cost of its
# own. NOTE: the congressional `PRICING` table in s6_stances.py still claims grok is $3/$15,
# which is stale by ~6x on output.
_RATES = {"x-ai/grok-4.3": (1.25, 2.50), "google/gemini-2.5-flash-lite": (0.10, 0.40)}


def _spend(llm, model: str) -> float:
    if getattr(llm, "cost", 0.0):
        return llm.cost
    pin, pout = _RATES.get(model, (1.25, 2.50))
    return llm.prompt_tokens / 1e6 * pin + llm.completion_tokens / 1e6 * pout
