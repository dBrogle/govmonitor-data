"""Find the speech passages that back each promise — E4's corroboration half.

The ledger's ranking signal is corroboration: a promise stated in the platform AND on an
Agenda47 page AND repeated across rallies is a firmer commitment than a one-off line, and
should outrank it. This module finds those repetitions and attaches them as receipts.

**Why plain lexical matching is the right tool here, when it was the wrong tool for actions.**
The measured vocabulary gap that shaped this whole design — FR returns the right order at rank
1 for "national energy emergency" and nothing for "drill baby drill" — exists because promises
are campaign vocabulary and actions are legal vocabulary. Corroboration does not cross that
gap: it matches campaign vocabulary to campaign vocabulary. He says "no tax on tips" in the
platform and "no tax on tips" at a rally. So lexical overlap works well here, costs nothing,
and is fully auditable. Frame normalization is for promise->ACTION; it is not needed
promise->SPEECH.

Two-step, cheapest-first:
  1. A recall-oriented regex keeps only commitment-bearing sentences (measured: ~17% of
     characters with a +/-1 sentence window), so 2M chars of rally transcript becomes a few
     hundred thousand.
  2. Lexical scoring against each promise's own words picks the top candidates, which a cheap
     model then verifies. Regex does recall, scoring does ranking, the model does precision.
"""

import re
from collections import Counter

from .llm import call_structured
from .models import Statement

# Forward-commitment language. Deliberately over-broad: it catches "I'll bet..." and "we'll
# take the regulation cut", and that is correct — recall here, precision later. Measured on a
# real 36-document sample: 5.9% of sentences, ~17% of characters with the context window.
COMMITMENT = re.compile(r"""(?ix)
 \b(
   (i|we|it|they|that|this) \s* ('|’)?(m|re|ll|s)? \s* (am|are|is)? \s* going \s+ to
 | (i|we|they|it|that) \s* ('|’) \s* ll \b
 | (i|we|my\s+administration|this\s+administration|the\s+united\s+states) \s+ will \b
 | will \s+ be \s+ \w+ing
 | on \s+ day \s+ one
 | (i|we) \s+ (pledge|promise|vow|commit|guarantee)
 | (i|we) \s+ (am|are) \s+ (ending|building|bringing|cutting|signing|imposing|creating|launching)
 | (no|zero) \s+ tax(es)? \s+ on
 | (i|we) \s+ intend \s+ to
 | (my|our) \s+ (plan|goal|promise|pledge) \s+ is
 | (i|we) \s+ (would|shall) \s+ \w+
 )""")

_SENT = re.compile(r"(?<=[.!?])\s+")

# Campaign-speech filler that carries no topical signal and would otherwise dominate overlap
# scoring, since it appears in nearly every sentence of every rally.
_STOP = frozenset("""
a an and are as at be been but by for from had has have he her his i if in into is it its me
my of on or our ours she that the their them they this to us was we were what when which who
will with you your would could should do does did not no nab n't going get got go make made
say said very much many great really thing things people country american america president
trump joe biden going gonna know like just now new right want way well going year years
""".split())

_WORD = re.compile(r"[a-z][a-z'-]{2,}")

# Conservative suffix stripping. Deliberately not a real stemmer: aggressive stemming invents
# matches, and every false match here becomes a wrong receipt or a wrong candidate action.
# This exists because exact word matching missed a promise about "tips" against a bill summary
# that says "tipped income" — a morphological gap, not a semantic one.
# Conservative morphological normalization, following the actual English rules rather than a
# general-purpose stemmer. Aggressive stemming invents matches, and every false match here
# becomes a wrong receipt or a wrong candidate action.
#
# It exists because exact matching missed a promise about "tips" against a bill summary saying
# "tipped income". Two rules had to be right, and both were wrong on the first attempt:
#   - `-es` is only a plural ending after s/x/z/ch/sh ("boxes"->"box"). Applying it blindly
#     turned "rates" into "rat" while "rate" stayed "rate".
#   - Doubled final consonants collapse after -ed/-ing ("tipped"->"tip"), EXCEPT l/s/z
#     ("drilling"->"drill", not "dril"). This is Porter's rule and it matters here: "drill" is
#     a load-bearing word in an energy ledger.
_MIN_BASE = 3
_ES_STEMS = ("s", "x", "z", "ch", "sh")
_DOUBLED = re.compile(r"([bdfgmnprt])\1$")   # note: l, s, z deliberately excluded


def _stem(w: str) -> str:
    if len(w) - 3 >= _MIN_BASE and w.endswith("ies"):
        return w[:-3] + "y"
    for suf in ("ations", "ation", "ings", "ing", "ed"):
        if len(w) - len(suf) >= _MIN_BASE and w.endswith(suf):
            base = w[: -len(suf)]
            if suf in ("ing", "ings", "ed"):
                base = _DOUBLED.sub(r"\1", base)
            return base
    if len(w) - 2 >= _MIN_BASE and w.endswith("es") and w[:-2].endswith(_ES_STEMS):
        return w[:-2]
    if len(w) - 1 >= _MIN_BASE and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


MIN_SENTENCE_CHARS = 40
MAX_SENTENCE_CHARS = 400


def commitment_sentences(statement: Statement) -> list[str]:
    """Sentences in a speech that use forward-commitment language."""
    text = statement.verbatim_text or statement.text
    out = []
    for s in _SENT.split(text):
        s = " ".join(s.split())
        if MIN_SENTENCE_CHARS <= len(s) <= MAX_SENTENCE_CHARS and COMMITMENT.search(s):
            out.append(s)
    return out


def _terms(text: str) -> Counter:
    return Counter(_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP)


class PromiseIndex:
    """Lexical index over the promises, for scoring speech sentences against them."""

    def __init__(self, promises: list[tuple[str, str]]):
        """promises: (promise_id, searchable_text) — title + object + quote concatenated."""
        self.ids = [p[0] for p in promises]
        self.terms = [_terms(p[1]) for p in promises]
        # Document frequency, so a term shared by many promises discriminates less. With ~60
        # promises this is a light touch, but "border" appearing in six of them should not
        # count as much as "tips" appearing in one.
        df = Counter()
        for t in self.terms:
            df.update(set(t))
        self.df = df
        self.n = max(1, len(promises))

    def score(self, sentence: str) -> list[tuple[str, float]]:
        """(promise_id, score) for every promise, best first. Score is overlap weight."""
        st = _terms(sentence)
        if not st:
            return []
        out = []
        for pid, pt in zip(self.ids, self.terms):
            shared = set(st) & set(pt)
            if not shared:
                continue
            # Weight each shared term by inverse document frequency across promises.
            score = sum(1.0 / (1 + self.df[w]) for w in shared)
            # Normalize by promise length so verbose promises don't win by default.
            out.append((pid, score / (1 + len(pt) ** 0.5)))
        return sorted(out, key=lambda x: -x[1])


# ── verification ──────────────────────────────────────────────────────────────
#
# Lexical scoring alone is a BAD ranking signal, and the data showed it plainly: the vague
# promise "Rebuilding America's Depleted Military" drew 217 lexical hits, nearly all generic
# rally boilerplate ("We will make it bigger, better, and stronger than ever before"), while
# the precise "No tax on tips" drew few but exact ones. Ranking on raw hits would put vague
# promises at the top of the ledger — the exact opposite of "common themes backed by multiple
# things he actually said".
#
# So lexical scoring only NOMINATES candidates; a model confirms them, and corroboration is
# counted in DISTINCT SPEECHES with at least one confirmed line. Distinct speeches is the right
# unit: saying a thing at twelve rallies is twelve pieces of evidence; saying it three times in
# one rally is one.

from pydantic import BaseModel

MAX_CANDIDATES_PER_PROMISE = 10
MIN_LEXICAL_SCORE = 0.05


class _Verdict(BaseModel):
    supporting_indices: list[int]


VERIFY_SYSTEM = """\
You check whether quotes from campaign speeches actually restate a specific campaign promise.

You are given ONE promise and a numbered list of candidate sentences. Return the indices of
sentences that state THE SAME COMMITMENT as the promise.

Be strict. A sentence supports the promise ONLY if a reader would agree it is the candidate
promising the same thing, ABOUT THE SAME SUBJECT. These do NOT count:
  - Generic patriotic or campaign boilerplate ("we will make America stronger than ever",
    "we will restore the republic", "our future will be brighter").
  - A NEIGHBOURING policy in the same broad area but about a different subject. This is the
    most common mistake, so check it explicitly. For the promise "keep men out of women's
    sports", a sentence promising to "get critical race theory and transgender insanity out
    of our schools" does NOT count: the subject there is school curricula, not athletics
    eligibility. Those belong to a different promise on this ledger.
  - Describing a problem the promise addresses, without committing to the remedy.
  - Attacks on opponents.

A sentence DOES count when it commits to the same act on the same subject, even if worded
differently or more narrowly than the promise.

Ask yourself: if this quote were printed underneath this promise as the evidence for it, would
a fair-minded reader who disagreed with the candidate accept that it belongs there? If not,
leave it out.

Return an empty list if none qualify. An empty list is a perfectly good answer and is much
better than stretching to find support.
"""


def verify(llm, promise_title: str, promise_object: str,
           candidates: list[str]) -> list[int]:
    """Indices of candidates that genuinely restate the promise.

    An empty list on transient failure is safe HERE in a way it is not elsewhere: corroboration
    only ever ADDS supporting quotes, so losing one costs evidence, never accuracy. A terminal
    refusal still raises — silently returning "no corroboration anywhere" for a whole run would
    quietly strip every promise of its backing quotes.
    """
    if not candidates:
        return []
    listing = "\n".join(f"{i}. {c}" for i, c in enumerate(candidates))
    user = (f"PROMISE: {promise_title}\n"
            f"WHAT IT ACTS ON: {promise_object}\n\n"
            f"CANDIDATE SENTENCES:\n{listing}")
    v = call_structured(llm, VERIFY_SYSTEM, user, _Verdict)
    if not v:
        return []
    return [i for i in v.supporting_indices if 0 <= i < len(candidates)]


def nominate(index: "PromiseIndex", speeches: list[Statement]
             ) -> dict[str, list[tuple[str, str]]]:
    """promise_id -> [(speech_id, sentence)], the lexical shortlist for verification.

    Deduplicates repeated sentences: he delivers the same line verbatim at rally after rally,
    and the same text twice is one piece of evidence, not two.
    """
    scored: dict[str, list[tuple[float, str, str]]] = {}
    for speech in speeches:
        for sentence in commitment_sentences(speech):
            ranked = index.score(sentence)
            if not ranked:
                continue
            pid, score = ranked[0]
            if score >= MIN_LEXICAL_SCORE:
                scored.setdefault(pid, []).append((score, speech.id, sentence))

    out: dict[str, list[tuple[str, str]]] = {}
    for pid, rows in scored.items():
        seen: set[str] = set()
        picked: list[tuple[str, str]] = []
        for _, sid, sentence in sorted(rows, key=lambda r: -r[0]):
            key = " ".join(sentence.lower().split())[:120]
            if key in seen:
                continue
            seen.add(key)
            picked.append((sid, sentence))
            if len(picked) >= MAX_CANDIDATES_PER_PROMISE:
                break
        out[pid] = picked
    return out
