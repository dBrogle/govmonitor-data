"""Stage E7: judge each promise kept or broken. The one political judgment, on grok.

This is where a verdict gets attached to a person's name, so it is the most carefully hedged
stage in the pipeline:

  - Full legal text is pulled ON DEMAND for the shortlisted candidates only. E2 deliberately
    collects no bulk text (federalregister.gov blocks it and serves the block page as HTTP
    200), but a verdict deserves more than a title, and a few hundred documents fetched
    politely is affordable where 588 was not.
  - Negative promises are detected and flagged, because they invert the core logic: "no cuts
    to Social Security" is kept by the ABSENCE of a contrary action.
  - Guardrails are re-enforced in code after the model answers, not merely requested in the
    prompt. See `services/executive/adjudicate.py`.

Run:
    python pipeline/run_executive.py adjudicate [--force]
"""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path

from services.executive import action_text
from services.executive.link import best_passage
from services.executive.adjudicate import adjudicate
from services.executive.sources.federal_register import fetch_text
from services.executive.sources.http import PoliteSession
from services.executive import budget
from services.llm.openrouter import OpenRouterService

OUTPUT_DIR = Path(__file__).parent.parent / "output" / "e7_verdicts"
LEDGER_DIR = Path(__file__).parent.parent / "output" / "e4_ledger"
LINKS_DIR = Path(__file__).parent.parent / "output" / "e6_links"
ACTIONS_DIR = Path(__file__).parent.parent / "output" / "e2_actions"

ADJUDICATE_PARALLEL = 6
CONFIDENCE_FLOOR = 0.5

# federalregister.gov blocks bulk scraping. This is the endpoint that got us blocked, so the
# on-demand fetch is slow on purpose: a few hundred documents at 3s is ten minutes, once,
# cached forever after.
TEXT_CRAWL_DELAY = 3.0
# How much of an action's text the judge is shown. Applied to the BEST-MATCHING passage (see
# `link.best_passage`), not to the document's opening, so a longer budget buys relevant text
# rather than more boilerplate preamble.
EXCERPT_CHARS = 3000

# Promises KEPT BY ABSENCE — pledges to PRESERVE a status quo, where doing nothing is keeping.
#
# Deliberately NARROW, and the first version was not. It matched any negative-sounding phrasing
# and so flagged "No Tax on Tips" and "Keep Men Out of Women's Sports" as kept-by-absence — but
# both require AFFIRMATIVE ACTION (a signed tax bill; EO 14201). Telling the adjudicator that
# an empty shortlist supports `kept` for those would have credited him for doing nothing on
# promises that demanded a law. A false `kept` corrodes this ledger's credibility exactly as
# fast as a false `broken`.
#
# The real test is not "is it phrased negatively" but "is it kept by CHANGING NOTHING". A
# prohibition he must enact is a positive promise; only a pledge to leave something alone is
# negative.
#
# Erring toward POSITIVE is the safe direction: the adjudicator simply loses the inversion
# hint, and an empty shortlist yields `no_action_found` — which is never reported as broken.
_NEGATIVE = re.compile(
    r"(?i)("
    r"\bno cuts?\b|\bwithout cuts?\b|\bnever cut\b|\bnot? cut\b"
    r"|\bno changes? to\b|\bno reductions? (in|to)\b|\bno increases? (in|to) the (age|retirement)\b"
    r"|\bprotect .{0,40}\b(with no|from cuts|from changes)"
    r"|\bpreserve\b .{0,30}\bas (it is|they are)\b"
    r"|\bleave .{0,25} (alone|untouched|as is)\b"
    r")")


def is_negative_promise(promise: dict) -> bool:
    """Whether this promise is kept by CHANGING NOTHING.

    Not "is it phrased negatively" — a promise to ban or prohibit something still requires an
    act, and is therefore positive. Only a pledge to preserve a status quo inverts the
    evidence, making an empty shortlist support `kept` rather than `no_action_found`.
    """
    return bool(_NEGATIVE.search(f"{promise['title']} {promise.get('quote') or ''}"))


def output_path(slug: str) -> Path:
    return OUTPUT_DIR / f"{slug}.json"


def run(config: dict, force: bool = False) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    model = config.get("llm_model", "x-ai/grok-4.3")
    floor = config.get("confidence_floor", CONFIDENCE_FLOOR)
    print(f"\n{'='*70}\nE7: adjudicating — model={model}  confidence floor={floor}\n{'='*70}")

    for ledger_file in sorted(LEDGER_DIR.glob("*.json")):
        slug = ledger_file.stem
        out = output_path(slug)
        if out.exists() and not force:
            print(f"  [{slug}] cached — use --force to re-run")
            continue

        ledger = json.loads(ledger_file.read_text())
        links = {l["promise_id"]: l["candidates"]
                 for l in json.loads((LINKS_DIR / f"{slug}.json").read_text())["links"]}
        actions = {a["id"]: a
                   for a in json.loads((ACTIONS_DIR / f"{slug}.json").read_text())["actions"]}
        promises = ledger["ledger"]
        print(f"\n  [{slug}] {len(promises)} promises")

        # ── full text for shortlisted candidates only ─────────────────────
        wanted = {c["action_id"] for cs in links.values() for c in cs}
        excerpts = _fetch_excerpts(wanted, actions)
        print(f"    text available for {len(excerpts)}/{len(wanted)} shortlisted actions")

        llm = OpenRouterService(api_key=os.getenv("OPENROUTER_API_KEY"), model=model,
                                temperature=0.0)
        budget.track(llm)
        as_of = date.today().isoformat()

        def judge(promise: dict) -> dict:
            # Show the judge the passage retrieval actually matched, not the document's
            # opening. The same order can be shortlisted for several promises and the
            # relevant passage differs for each, so this is per-promise by necessity.
            cands = [dict(c, excerpt=best_passage(promise,
                                                  excerpts.get(c["action_id"], ""),
                                                  max_chars=EXCERPT_CHARS))
                     for c in links.get(promise["id"], [])]
            enriched = dict(promise, term_start=ledger["executive"]["term_start"], as_of=as_of)
            negative = is_negative_promise(promise)
            v = adjudicate(llm, enriched, cands, is_negative=negative,
                           confidence_floor=floor)
            return {
                "promise_id": promise["id"], "title": promise["title"],
                "is_negative_promise": negative,
                "candidates_considered": len(cands),
                **v.model_dump(),
                "supporting_actions": [
                    {"id": a, "identifier": actions.get(a, {}).get("identifier"),
                     "title": actions.get(a, {}).get("title"),
                     "date": actions.get(a, {}).get("date"),
                     "url": actions.get(a, {}).get("url")}
                    for a in v.supporting_action_ids
                ],
                # Acts that cut AGAINST the promise. Surfaced even when the verdict is not
                # `contradicted` — an act pulling the other way is worth showing a reader
                # beside a "kept", and hiding it would be the flattering choice.
                "contradicting": [
                    {"id": a, "identifier": actions.get(a, {}).get("identifier"),
                     "title": actions.get(a, {}).get("title"),
                     "date": actions.get(a, {}).get("date"),
                     "url": actions.get(a, {}).get("url")}
                    for a in v.contradicting_actions
                ],
            }

        verdicts = []
        with ThreadPoolExecutor(max_workers=ADJUDICATE_PARALLEL) as pool:
            futures = [pool.submit(judge, p) for p in promises]
            for i, fut in enumerate(as_completed(futures), 1):
                verdicts.append(fut.result())
                if i % 10 == 0:
                    print(f"    {i}/{len(promises)}")

        order = {p["id"]: i for i, p in enumerate(promises)}
        verdicts.sort(key=lambda v: order.get(v["promise_id"], 999))

        by_status: dict[str, int] = {}
        for v in verdicts:
            by_status[v["status"]] = by_status.get(v["status"], 0) + 1

        payload = {
            "executive": ledger["executive"],
            "adjudicated_at": datetime.now(timezone.utc).isoformat(),
            "as_of": as_of,
            "llm_model": model, "temperature": 0.0, "confidence_floor": floor,
            "counts": {"promises": len(verdicts), "by_status": by_status,
                       "negative_promises": sum(1 for v in verdicts
                                                if v["is_negative_promise"])},
            "cost_usd": round(_spend(llm), 4),
            "verdicts": verdicts,
        }
        out.write_text(json.dumps(payload, indent=2, default=str))

        print(f"\n    {dict(sorted(by_status.items(), key=lambda x: -x[1]))}")
        print(f"    cost: ${payload['cost_usd']:.4f}")
        print(f"    → {out}")


def _fetch_excerpts(wanted: set[str], actions: dict) -> dict[str, str]:
    """Full text for shortlisted actions, read through a disk cache.

    Laws already carry their CRS summary from E2. Everything else is fetched once at the
    crawl delay and cached, so re-running this stage to tune the adjudication prompt costs
    seconds instead of twelve minutes.

    Returns documents WHOLE. They used to be cut to their first 2,500 characters here, which
    silently decided what the judge could see: EO 14154 first mentions the EV mandate at
    character 3,384, so the adjudicator reported that nothing addressed it. Which passage to
    show depends on the promise being judged, and this function does not know it — so the
    choice belongs at the call site, via `link.best_passage`.
    """
    excerpts: dict[str, str] = {}
    session: PoliteSession | None = None
    fetched = cached = 0

    for aid in sorted(wanted):
        a = actions.get(aid)
        if not a:
            continue
        if a.get("text"):
            excerpts[aid] = a["text"]
            continue

        hit = action_text.get(aid)
        if hit is not None:
            cached += 1
            if hit:
                excerpts[aid] = hit
            continue

        if not a.get("text_url"):
            continue
        if session is None:
            session = PoliteSession(crawl_delay=TEXT_CRAWL_DELAY, retries=3)
        try:
            text = fetch_text(session, a["text_url"])
        except Exception:
            # A blocked or missing document is not fatal: the title and frame still describe
            # the act, and the model is told the shortlist may be imperfect. Cache the miss so
            # we don't pay the crawl delay for it again.
            action_text.put_miss(aid)
            continue
        fetched += 1
        action_text.put(aid, text)
        excerpts[aid] = text

    if fetched or cached:
        print(f"    action text: {cached} cached, {fetched} fetched")
    return excerpts


_RATES = {"x-ai/grok-4.3": (1.25, 2.50)}


def _spend(llm) -> float:
    if getattr(llm, "cost", 0.0):
        return llm.cost
    pin, pout = _RATES.get(llm.model, (1.25, 2.50))
    return llm.prompt_tokens / 1e6 * pin + llm.completion_tokens / 1e6 * pout
