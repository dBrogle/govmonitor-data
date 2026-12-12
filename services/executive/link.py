"""Find candidate actions for each promise — E6. No model runs here.

This is the payoff for framing both sides. Because promises and actions now share one
vocabulary, candidate retrieval is a structured filter plus lexical overlap: cheap, instant,
and fully auditable — a human can read exactly why an action was shortlisted for a promise.

Three filters, cheapest first:

  1. TEMPORAL — `promise_date < term_start <= action_date`. Free precision bought by the
     campaign-first design: it removes a whole class of false matches with a date comparison.
     (Enforced upstream too, but a linker that assumed it would be wrong the day someone adds
     a second-term executive.)
  2. DOMAIN — same policy area, with a small set of adjacencies. Domain is a coarse net: it
     must not be the thing that decides a match, only the thing that stops us scoring 558
     actions against every promise.
  3. LEXICAL — overlap between the two `object` fields, plus titles. This is where the shared
     vocabulary does the work: "domestic oil and gas production" on both sides scores 1.0.

What comes out is a SHORTLIST, not a verdict. E7 decides whether any of these actually fulfils
the promise, and is explicitly allowed to answer "none of them".
"""

import math
from collections import Counter

from .corroborate import _terms

TOP_K = 8

# A shortlist entry has to clear this to be worth an adjudication call. Low on purpose: the
# cost of a spurious candidate is one extra line in a prompt, while the cost of missing the
# real action is a kept promise reported as `no_action_found` — an accusation.
MIN_SCORE = 0.04

# Domains that routinely fulfil each other's promises. Kept deliberately short: every adjacency
# widens the net for every promise in that domain, and the lexical score has to work harder.
ADJACENT = {
    "immigration": {"crime", "foreign_policy"},
    "crime": {"immigration"},
    "trade": {"economy", "foreign_policy"},
    "economy": {"trade", "taxation", "energy"},
    "taxation": {"economy"},
    "energy": {"environment", "economy"},
    "environment": {"energy"},
    "foreign_policy": {"defense", "trade", "immigration"},
    "defense": {"foreign_policy"},
    "social_policy": {"education", "civil_liberties"},
    "education": {"social_policy"},
    "civil_liberties": {"social_policy", "government_reform"},
    "government_reform": {"civil_liberties", "elections"},
    "elections": {"government_reform"},
    "healthcare": {"entitlements"},
    "entitlements": {"healthcare"},
    "housing": {"economy"},
}

# Instruments that satisfy each other. A promise to "issue an order" is kept just as well by
# signing a bill that does the same thing — insisting the instrument match exactly would report
# real kept promises as broken, which is the most damaging error this system can make.
INSTRUMENT_BONUS = 0.25
COMPATIBLE = {
    "issue_order": {"sign_legislation", "declare_emergency", "deregulate", "defund", "fire",
                    "designate"},
    "sign_legislation": {"issue_order", "fund", "defund"},
    "impose_tariff": {"issue_order", "sanction"},
    "deport": {"issue_order", "prosecute"},
    "build": {"issue_order", "fund", "sign_legislation"},
    "deregulate": {"issue_order", "sign_legislation"},
    "defund": {"issue_order", "sign_legislation"},
    "fire": {"issue_order"},
    "achieve_outcome": set(),   # anything may serve an outcome; domain+lexical must carry it
}


# A LEGISLATIVE summary this long describes an act with many distinct provisions.
BROAD_SCOPE_CHARS = 12000

# At most this many omnibus bills per shortlist, leaving room for targeted actions.
MAX_BROAD_SCOPE_CANDIDATES = 2

# Sources whose documents can be omnibus. Deliberately restricted to legislation.
_LEGISLATIVE_SOURCES = {"congress_gov"}


def _is_broad_scope(action: dict) -> bool:
    """An omnibus BILL — many unrelated provisions under one title.

    Length alone used to decide this, which was safe only while executive orders reached
    retrieval with no body text at all. Once orders carry their full text (~31,000 characters
    for EO 14154) every order would clear the threshold, and both consequences are wrong:
    orders would bypass the domain filter they genuinely belong in, and the 2-per-shortlist
    omnibus quota — written to stop appropriations bills crowding out targeted acts — would
    instead cap the targeted acts themselves at two.

    So the test is what it always meant: legislation, long enough to be doing many things.
    """
    if action.get("source") not in _LEGISLATIVE_SOURCES:
        return False
    return len(action.get("text") or "") >= BROAD_SCOPE_CHARS


def _domains_for(domain: str | None) -> set[str] | None:
    """None means "do not filter" — used for promises that span domains."""
    if domain is None:
        return None
    return {domain} | ADJACENT.get(domain, set())


# How much a summary-only match is worth relative to a title/object match. Below 1.0 because a
# bill MENTIONING a subject is weaker evidence than an order NAMED for it — but well above zero,
# because for legislation it is the only evidence there is.
SUMMARY_WEIGHT = 0.55

# Passage size for windowed scoring. Large enough that a provision and its context stay
# together, small enough that an unrelated section cannot borrow credit from a neighbour.
WINDOW_CHARS = 3000
WINDOW_STRIDE = 1500          # overlap, so a provision is never split across two windows


class TermWeights:
    """Inverse document frequency over the action corpus.

    Windowing alone was not enough. A 3,000-character window of any large bill contains
    "state", "power", "return", "people" — so "Dismantle the Deep State and Return Power to
    the People" still matched the appropriations act at 0.53. Coverage has to be weighted by
    how much each term actually discriminates: "tipped" and "cartel" identify a subject,
    "state" and "program" identify nothing.

    Built over FULL documents — title, framed object, and summary text. Titles alone were far
    too sparse to estimate commonality: "america" came out as rare (idf 6.5) simply because few
    TITLES contain that exact token, which is the opposite of the truth. Document frequency
    counts documents containing a term, so a long summary cannot distort it — it contributes
    one to each term's count regardless of length.

    With full-document statistics the separation is clean. Against the same 168k reconciliation
    bill: the tax promise scores 0.71 (matching tax, cut, income, rate, worker) while
    "Dismantle the Deep State" scores 0.32 (matching only federal, plan, state — never deep,
    dismantle, bureaucrat, or power).
    """

    def __init__(self, docs: list[str]):
        self.n = max(1, len(docs))
        df = Counter()
        for d in docs:
            df.update(set(_terms(d)))
        self.df = df

    def weight(self, term: str) -> float:
        # +1 smoothing; a term seen in every document contributes ~0.
        return math.log(self.n / (1 + self.df.get(term, 0)))

    def coverage(self, wanted: set, present: set) -> float:
        """Share of the promise's DISCRIMINATING vocabulary that appears."""
        total = sum(self.weight(t) for t in wanted)
        if total <= 0:
            return 0.0
        return sum(self.weight(t) for t in wanted & present) / total


def _best_window_score(p_terms, text: str, weights: "TermWeights | None") -> float:
    """Weighted coverage against the single best-matching passage of a long document."""
    if not p_terms:
        return 0.0
    wanted = set(p_terms)
    best = 0.0
    for start in range(0, len(text), WINDOW_STRIDE):
        window = text[start:start + WINDOW_CHARS]
        if len(window) < 200:
            break
        present = set(_terms(window))
        covered = (weights.coverage(wanted, present) if weights
                   else len(wanted & present) / len(wanted))
        if covered > best:
            best = covered
            if best >= 0.999:
                break
    return best * SUMMARY_WEIGHT


def best_passage(promise: dict, text: str, max_chars: int = WINDOW_CHARS,
                 weights: "TermWeights | None" = None) -> str:
    """The passage of `text` most relevant to `promise` — what a reader would be shown.

    Adjudication used to receive the document's OPENING characters, which is the same mistake
    the CRS summaries taught us once already: there is no reason the provision fulfilling a
    promise appears early. EO 14154 runs 31,083 characters and first says "electric vehicle"
    at character 3,384, past the 2,500-character head the adjudicator was given. It duly
    reported that nothing in the shortlist addressed the EV mandate — true of the excerpt it
    saw, false of the order it named.

    Retrieval already locates the right passage in order to SCORE the document; this returns
    that same passage so the judge reads what the search actually matched.
    """
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    p_terms = _terms(f"{promise.get('object', '')} {promise.get('title', '')}")
    if not p_terms:
        return text[:max_chars]

    wanted, best, best_start = set(p_terms), -1.0, 0
    for start in range(0, len(text), WINDOW_STRIDE):
        window = text[start:start + max_chars]
        if len(window) < 200:
            break
        present = set(_terms(window))
        covered = (weights.coverage(wanted, present) if weights
                   else len(wanted & present) / len(wanted))
        if covered > best:
            best, best_start = covered, start

    # Nothing matched anywhere: fall back to the opening, which at least carries the purpose
    # clause. A zero-coverage document is one the judge should be free to call irrelevant.
    if best <= 0:
        return text[:max_chars]
    return text[best_start:best_start + max_chars]


def _score(promise: dict, action_frame: dict, action_title: str,
           action_text: str = "", weights: "TermWeights | None" = None) -> float:
    p_terms = _terms(f"{promise['object']} {promise['title']}")
    a_terms = _terms(f"{action_frame['object']} {action_title}")
    if not p_terms:
        return 0.0

    # Jaccard over the short fields: symmetric, bounded, easy to explain to a reader.
    score = 0.0
    if a_terms:
        shared = set(p_terms) & set(a_terms)
        if shared:
            score = len(shared) / len(set(p_terms) | set(a_terms))

    # Long CRS summaries are scored on their BEST-MATCHING WINDOW, not the whole document.
    #
    # Whole-document containment was the obvious approach and it was wrong in both directions.
    # Jaccard punishes length, so a 168,000-character summary scores ~0 against a ten-word
    # promise however squarely it covers it — that hid the term's main tax law. But plain
    # containment overcorrects: a document that mentions everything contains *something* for
    # every promise, so omnibus bills flooded every shortlist and crowded out the relevant
    # executive orders. "Dismantle the Deep State" came back with the reconciliation bill, an
    # appropriations act, and the Holocaust Expropriated Art Recovery Act.
    #
    # Windowing asks the right question: is there a PASSAGE of this act that is actually about
    # this promise? A 168k bill has a dense passage about tipped income and none about the
    # civil service, so the tax promise matches it and the deep-state promise does not.
    if action_text:
        score = max(score, _best_window_score(p_terms, action_text, weights))

    pi, ai = promise["instrument"], action_frame["instrument"]
    if pi == ai or ai in COMPATIBLE.get(pi, set()):
        score += INSTRUMENT_BONUS
    return score


def _multi_component_candidates(promise: dict, components: list[str], actions: list[dict],
                                term_start: str, top_k: int,
                                weights: "TermWeights | None") -> list[dict]:
    """Union of per-component shortlists, so every commitment gets looked for.

    Slots are divided across components rather than pooled by score: a component with an
    obvious match would otherwise take the whole shortlist and leave the harder commitments
    unrepresented — which is exactly the failure this function exists to prevent.
    """
    per = max(2, top_k // (len(components) + 1))
    seen: set[str] = set()
    out: list[dict] = []

    # Search the WHOLE promise first, and keep its results at the head of the shortlist.
    #
    # Per-component search alone was a regression: a component's own words often emphasise the
    # wrong thing. Every component of "Cut Federal Funding for Any School Pushing Critical Race
    # Theory..." begins "cut federal funding", which lexically matches appropriations bills —
    # so the shortlist filled with spending legislation while EO 14190, "Ending Radical
    # Indoctrination in K-12 Schooling", sat in the corpus unretrieved. The framed object
    # ("public school funding for curriculum promoting critical race theory") finds it easily.
    whole = dict(promise, components=[])
    searches = [(None, whole)] + [
        # Keep the promise's domain (plus adjacency) on component searches. Disabling the
        # filter entirely was the other half of the regression — it let "Secure Our Elections"
        # match the Taiwan Assurance Implementation Act.
        (component, dict(promise, object=component, title=component, components=[]))
        for component in components
    ]

    for component, sub in searches:
        for cand in candidates_for(sub, actions, term_start, top_k=per, weights=weights):
            if cand["action_id"] in seen:
                continue
            seen.add(cand["action_id"])
            out.append(dict(cand, matched_component=component))
    return out[: top_k * 2]


def build_weights(actions: list[dict]) -> TermWeights:
    """IDF over the action corpus. Build once per run and pass into `candidates_for`."""
    return TermWeights([
        f"{e['action'].get('title', '')} {(e.get('frame') or {}).get('object', '')} "
        f"{e['action'].get('text', '')}"
        for e in actions
    ])


def candidates_for(promise: dict, actions: list[dict], term_start: str,
                   top_k: int = TOP_K, weights: "TermWeights | None" = None) -> list[dict]:
    """Shortlist of candidate actions for one promise, best first.

    A MULTI-COMPONENT promise is searched once per component and the results unioned. Searching
    only the framed component is how "Prevent World War Three, Restore Peace in Europe and in
    the Middle East, and Build a Great Iron Dome" came back with nothing but missile-defense
    orders — the two peace commitments were never even looked for, and the row was then marked
    kept on the strength of the one part that had an easy match.

    Such a promise also spans DOMAINS (peace in Europe is foreign policy; a missile shield is
    defense), so the domain filter is dropped for it. Filtering a multi-domain promise to the
    single domain of its largest component is the same mistake in a different place.

    `actions`: [{action, frame, substantive}] — ceremonial acts are skipped; a commemorative
    proclamation never fulfils a policy promise.
    """
    if promise.get("date") and promise["date"] >= term_start:
        return []           # not a campaign promise at all

    components = [c for c in (promise.get("components") or []) if c.strip()]
    if len(components) > 1:
        return _multi_component_candidates(promise, components, actions, term_start,
                                           top_k, weights)

    allowed = _domains_for(promise["domain"])
    scored = []
    for entry in actions:
        frame, action = entry.get("frame"), entry["action"]
        if not frame or not entry.get("substantive"):
            continue
        if action.get("date") and action["date"] < term_start:
            continue
        # Broad-scope legislation BYPASSES the domain filter.
        #
        # An omnibus bill does dozens of unrelated things, so pinning it to a single domain is
        # meaningless — PL 119-21 (taxes, SNAP, the debt limit, defense) was framed
        # `entitlements` purely because SNAP appeared in the excerpt the framer saw, which hid
        # the term's main tax law from every tax promise. For these, the long summary text is
        # the real signal and containment scoring can carry the match on its own.
        if allowed is not None and frame["domain"] not in allowed \
                and not _is_broad_scope(action):
            continue
        s = _score(promise, frame, action["title"], action.get("text") or "", weights)
        if s >= MIN_SCORE:
            scored.append((s, entry))

    scored.sort(key=lambda r: -r[0])

    # Cap how much of a shortlist omnibus legislation may occupy.
    #
    # Broad-scope bills bypass the domain filter (they genuinely do many things) and their
    # long summaries let windowed scoring find *something* for most promises. Left alone they
    # crowd out the targeted executive orders that are usually the real answer: "Dismantle the
    # Deep State" came back with the reconciliation bill, an appropriations act and the
    # Holocaust Expropriated Art Recovery Act ahead of any relevant order. Scoring tweaks
    # narrowed the gap but never fixed the shape of the problem — a quota does, because the
    # question is not "is this bill relevant" but "how many slots may bills take".
    picked, broad = [], 0
    for score, entry in scored:
        if _is_broad_scope(entry["action"]):
            if broad >= MAX_BROAD_SCOPE_CANDIDATES:
                continue
            broad += 1
        picked.append((score, entry))
        if len(picked) >= top_k:
            break
    scored = picked

    return [
        {
            "action_id": e["action"]["id"],
            "identifier": e["action"].get("identifier"),
            "title": e["action"]["title"],
            "date": e["action"]["date"],
            "url": e["action"]["url"],
            "text_url": e["action"].get("text_url"),
            "instrument": e["frame"]["instrument"],
            "object": e["frame"]["object"],
            "link_score": round(s, 4),
        }
        for s, e in scored[:top_k]
    ]
