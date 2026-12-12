"""Merge duplicate promises, rank by corroboration, cap the ledger — E4's deterministic half.

No model runs here. Which promises appear on a "kept vs. broken" ledger is editorially
consequential, so the parts that can be arithmetic ARE arithmetic: a reader can recompute the
ranking by hand, and no model gets an opportunity to quietly prefer one kind of promise.

The judgment calls sit either side of this module — grok's checkability gate before it, grok's
adjudication after.
"""

from collections import Counter

from .corroborate import _terms

# Two promises are the same commitment when their content terms overlap this much (Jaccard).
#
# Tuned against all 162 same-domain pairs in the real corpus, not picked a priori. The boundary
# is unusually clean — genuine duplicates and merely-related promises sit either side of a
# visible gap:
#
#   1.000  "Protecting Students from the Radical Left"  x2   <- same page, two snapshots
#   0.636  "Ending the Nightmare of the Homeless..."    x2   <- same page, two snapshots
#   0.417  platform "Protect Social Security and Medicare"
#          || agenda47 "We Must Protect Medicare and Social Security"   <- true duplicate
#   ----------------------------------------------------------------- 0.40
#   0.357  "#1 Lowest Cost Energy" || "Making America Energy Independent"
#                                                  <- related, but DIFFERENT commitments
#   0.333  "End the Weaponization" || "Our Country Has Become the Investigation Capitol"
#
# Worth knowing for expectations: only 3 pairs in 73 candidates are true duplicates, so merging
# is a small cleanup, not a load-bearing mechanism. Its real value is that a 30-row ledger is
# exactly where a duplicate row looks worst.
MERGE_THRESHOLD = 0.40

# Source weights for ranking. A formal written platform plank is the campaign's own headline
# commitment and outranks a policy page, which in turn outranks a rally line.
SOURCE_WEIGHT = {"platform": 3.0, "agenda47": 2.0, "app_speech": 1.0}


def _similarity(a: str, b: str) -> float:
    ta, tb = set(_terms(a)), set(_terms(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def merge_duplicates(candidates: list[dict]) -> list[dict]:
    """Collapse promises that state the same commitment.

    Grouped by DOMAIN ONLY, not domain+instrument as originally designed. The framing model's
    instrument choice turned out to be noisy for the same underlying commitment — "seal the
    border" frames as `achieve_outcome` while its Agenda47 counterpart frames as `issue_order`
    — so requiring instruments to match would have left obvious duplicates side by side on a
    30-row ledger, which is the one place a duplicate is most visible.

    Each candidate: {id, source, title, object, quote, domain, instrument, specificity, ...}.
    The surviving row keeps the highest-weighted source's title (platform phrasing is what
    readers recognize) and absorbs the others as additional evidence.
    """
    by_domain: dict[str, list[dict]] = {}
    for c in candidates:
        by_domain.setdefault(c["domain"], []).append(c)

    merged: list[dict] = []
    for domain_candidates in by_domain.values():
        # Strongest source first, then most specific, so the canonical row is the best-stated
        # version of the commitment and weaker restatements fold into it.
        ordered = sorted(
            domain_candidates,
            key=lambda c: (-SOURCE_WEIGHT.get(c["source"], 1.0), -c["specificity"]),
        )
        clusters: list[dict] = []
        for cand in ordered:
            text = f"{cand['title']} {cand['object']}"
            for cluster in clusters:
                if _similarity(text, cluster["_text"]) >= MERGE_THRESHOLD:
                    cluster["merged_from"].append(
                        {"id": cand["id"], "source": cand["source"],
                         "title": cand["title"], "quote": cand.get("quote")}
                    )
                    break
            else:
                cluster = dict(cand)
                cluster["_text"] = text
                cluster["merged_from"] = []
                clusters.append(cluster)
        merged.extend(clusters)

    for m in merged:
        m.pop("_text", None)
    return merged


def rank(promises: list[dict]) -> list[dict]:
    """Score by corroboration and sort. Pure arithmetic — recomputable by hand.

    `corroboration_score` counts EVIDENCE, weighted by how formal each piece is:
      - the promise's own source (platform 3, Agenda47 2)
      - each additional source it merged with
      - each DISTINCT SPEECH containing a verified restatement (1 each)

    Distinct speeches, not sentences, is the unit: saying a thing at twelve rallies is twelve
    pieces of evidence; saying it three times in one rally is one. Without that, a single
    repetitive rally would outweigh a genuinely recurring theme.

    `source_diversity` breaks ties toward promises he made in more than one register — a plank
    he also argued for on the stump beats one that only ever appeared on paper.
    """
    for p in promises:
        sources = {p["source"], *(m["source"] for m in p.get("merged_from", []))}
        weight = sum(SOURCE_WEIGHT.get(s, 1.0) for s in sources)
        speeches = len(p.get("corroborating_speeches", []))
        p["corroboration_score"] = round(weight + speeches, 2)
        p["source_diversity"] = len(sources | ({"app_speech"} if speeches else set()))

    return sorted(
        promises,
        key=lambda p: (-p["corroboration_score"], -p["source_diversity"], -p["specificity"]),
    )


def summarize(promises: list[dict]) -> dict:
    return {
        "by_domain": dict(Counter(p["domain"] for p in promises).most_common()),
        "by_instrument": dict(Counter(p["instrument"] for p in promises).most_common()),
        "by_source": dict(Counter(p["source"] for p in promises).most_common()),
        "merged_rows": sum(1 for p in promises if p.get("merged_from")),
        "with_speech_corroboration": sum(
            1 for p in promises if p.get("corroborating_speeches")),
    }
