"""Tests for the promise->action matching machinery (E4-E7).

Every case here is a regression from a bug found on real data. The comments say which, because
the failures were all subtle and all pushed the same direction — toward reporting a promise he
kept as one we found no action for.
"""

import pytest

from services.executive.adjudicate import Adjudication, _enforce
from services.executive.corroborate import _stem, _terms
from services.executive.link import _is_broad_scope, _score
from services.executive.select import _similarity, merge_duplicates, rank


# ── stemming ──────────────────────────────────────────────────────────────────
#
# Added because a promise about "tips" missed a bill summary saying "tipped income". The first
# two implementations were each wrong in a way that INVENTED matches instead.

@pytest.mark.parametrize("a,b", [
    ("tips", "tipped"),        # the case that started it
    ("cut", "cuts"),
    ("worker", "workers"),
    ("rate", "rates"),         # blind -es stripping made this "rat"
    ("drill", "drilling"),     # doubled-consonant collapse made this "dril"
    ("ban", "banned"),
    ("deport", "deportation"),
    ("tax", "taxes"),
    ("box", "boxes"),
    ("policy", "policies"),
    ("business", "businesses"),
])
def test_morphological_variants_agree(a, b):
    assert _stem(a) == _stem(b)


@pytest.mark.parametrize("a,b", [
    ("tax", "taxi"),
    ("border", "bordello"),
    ("cut", "cute"),
])
def test_unrelated_words_stay_distinct(a, b):
    """Over-stemming invents matches, and a false match here becomes a wrong receipt."""
    assert _stem(a) != _stem(b)


# ── linking ───────────────────────────────────────────────────────────────────

PROMISE = {"title": "Large Tax Cuts for Workers, and No Tax on Tips",
           "object": "income tax rates", "instrument": "sign_legislation",
           "domain": "taxation"}


def test_long_summary_matches_by_containment_not_jaccard():
    """A 168k-char CRS summary scores ~0 under Jaccard however squarely it covers a promise.

    This is why the term's main tax act was invisible to the tax promise: length alone buried
    it. Containment asks what we actually mean — how much of the promise's subject does this
    act address?
    """
    frame = {"object": "reconciliation", "instrument": "sign_legislation"}
    summary = ("This act reduces taxes on tipped income and overtime for workers, "
               "adjusting individual income tax rates. ") + ("unrelated provision. " * 4000)
    with_text = _score(PROMISE, frame, "An act to provide for reconciliation", summary)
    without = _score(PROMISE, frame, "An act to provide for reconciliation", "")
    assert with_text > without
    assert with_text > 0.4


def test_broad_scope_detects_omnibus_legislation():
    """Omnibus bills get one arbitrary frame, so they must bypass the domain filter."""
    assert _is_broad_scope({"source": "congress_gov", "text": "x" * 20000})
    assert not _is_broad_scope({"source": "congress_gov", "text": "short summary"})
    assert not _is_broad_scope({})


def test_long_executive_orders_are_not_treated_as_omnibus():
    """An order is long, not broad — and the distinction decides whether it can be retrieved.

    Once orders carry their full text, a length-only test would class every one of them as
    omnibus. They would then bypass the domain filter they belong in, and the 2-per-shortlist
    quota meant to stop appropriations bills crowding out targeted acts would cap the targeted
    acts at two instead. EO 14154 runs ~31,000 characters and is about exactly one thing.
    """
    eo = {"source": "federal_register", "text": "x" * 31000}
    assert not _is_broad_scope(eo)


def test_instrument_bonus_rewards_compatible_instruments():
    """A promise to 'issue an order' is kept just as well by signing a bill that does it.

    Requiring an exact instrument match would report real kept promises as broken.
    """
    p = dict(PROMISE, instrument="issue_order")
    compatible = _score(p, {"object": "income tax rates", "instrument": "sign_legislation"},
                        "Tax Act")
    unrelated = _score(p, {"object": "income tax rates", "instrument": "pardon"}, "Tax Act")
    assert compatible > unrelated


# ── merging ───────────────────────────────────────────────────────────────────

def test_merge_keeps_the_strongest_source_as_the_canonical_row():
    """Platform phrasing is what readers recognize, so it wins the row title."""
    rows = merge_duplicates([
        {"id": "a1", "source": "agenda47", "title": "We Must Protect Medicare and Social Security",
         "object": "Social Security and Medicare benefits", "domain": "entitlements",
         "instrument": "other", "specificity": 0.8},
        {"id": "p1", "source": "platform",
         "title": "Fight for and Protect Social Security and Medicare with No Cuts",
         "object": "Social Security and Medicare benefits", "domain": "entitlements",
         "instrument": "achieve_outcome", "specificity": 0.9},
    ])
    assert len(rows) == 1
    assert rows[0]["source"] == "platform"
    assert [m["id"] for m in rows[0]["merged_from"]] == ["a1"]


def test_related_but_distinct_promises_do_not_merge():
    """Measured on real data: two energy promises sit at 0.357, below the 0.40 threshold."""
    a = "America Must Have the #1 Lowest Cost Energy and Electricity on Earth energy prices"
    b = "President Trump on Making America Energy Independent Again energy independence"
    assert _similarity(a, b) < 0.40


def test_rank_counts_distinct_speeches_not_sentences():
    """Saying a thing at twelve rallies is twelve pieces of evidence; three times in one rally
    is one. Without this a single repetitive rally outweighs a genuinely recurring theme."""
    ranked = rank([
        {"id": "a", "source": "agenda47", "specificity": 0.9, "merged_from": [],
         "corroborating_speeches": ["s1", "s2", "s3", "s4"]},
        {"id": "b", "source": "platform", "specificity": 0.9, "merged_from": [],
         "corroborating_speeches": ["s1"]},
    ])
    assert [p["id"] for p in ranked] == ["a", "b"]      # 2+4=6 beats 3+1=4


# ── adjudication guardrails ───────────────────────────────────────────────────
#
# These are enforced in code, not merely asked for in the prompt. Each prevents a specific
# false accusation.

def _verdict(**kw):
    base = dict(status="broken", reasoning="r", supporting_action_ids=[], confidence=0.9)
    return Adjudication(**{**base, **kw})


def test_broken_without_deadline_or_citation_becomes_in_progress():
    """Otherwise the ledger drifts into 'everything not yet finished is a lie'."""
    r = _enforce(_verdict(), {"deadline": None}, [{"action_id": "a1"}], 0.5)
    assert r.status == "in_progress"


def test_broken_on_empty_shortlist_becomes_no_action_found():
    """'We did not find it' is not 'he did not do it' — our record omits agency rules,
    enforcement decisions, diplomacy and (a known gap) vetoes."""
    r = _enforce(_verdict(deadline="day one"), {"deadline": "day one"}, [], 0.5)
    assert r.status == "no_action_found"


def test_passed_deadline_with_cited_action_may_stay_broken():
    """The guardrails must not make `broken` unreachable — that would be its own dishonesty."""
    r = _enforce(_verdict(supporting_action_ids=["a1"]), {"deadline": "day one"},
                 [{"action_id": "a1"}], 0.5)
    assert r.status == "broken"


def test_low_confidence_becomes_unresolved():
    r = _enforce(_verdict(status="kept", supporting_action_ids=["a1"], confidence=0.3),
                 {"deadline": None}, [{"action_id": "a1"}], 0.5)
    assert r.status == "unresolved"


def test_no_action_found_survives_low_confidence():
    """`no_action_found` is already the humble answer; demoting it to `unresolved` would hide
    a real finding behind a shrug."""
    r = _enforce(_verdict(status="no_action_found", confidence=0.2), {"deadline": None},
                 [], 0.5)
    assert r.status == "no_action_found"


def test_invented_action_ids_are_stripped():
    """A citation the reader cannot follow is worse than no citation."""
    r = _enforce(_verdict(status="kept", supporting_action_ids=["real", "invented"]),
                 {"deadline": None}, [{"action_id": "real"}], 0.5)
    assert r.supporting_action_ids == ["real"]


def test_broken_without_any_citation_becomes_unresolved():
    """An accusation a reader cannot check is not publishable.

    Real case: a drug-pricing promise was adjudicated `broken` because its "Day One" deadline
    slipped, with reasoning that NAMED two real executive orders on the subject and then cited
    neither. That asserts he broke a promise while pointing at nothing — and it was wrong on
    the substance too, since he had acted, just late (see the `late is not broken` rule).
    """
    r = _enforce(_verdict(deadline="day one"), {"deadline": "day one"},
                 [{"action_id": "a1"}, {"action_id": "a2"}], 0.5)
    assert r.status == "unresolved"


def test_broken_with_deadline_and_citation_is_still_reachable():
    r = _enforce(_verdict(supporting_action_ids=["a1"]), {"deadline": "day one"},
                 [{"action_id": "a1"}], 0.5)
    assert r.status == "broken"


# ── contradiction / hypocrisy ─────────────────────────────────────────────────
#
# `contradicted` is the sharpest claim the system makes about a person — that he did the
# reverse of what he said, not merely that he hasn't got to it. It carries the same citation
# discipline as `broken`, but its evidence lives in a different field, and an earlier version
# of the guardrails silently downgraded well-cited contradictions because of that.

def _contra(**kw):
    base = dict(status="contradicted", reasoning="r", supporting_action_ids=[],
                contradicting_actions=[], confidence=0.9)
    return Adjudication(**{**base, **kw})


def test_cited_contradiction_survives():
    """Evidence lives in `contradicting_actions`, not `supporting_action_ids`. The deadline
    guardrail must not fire either: doing the reverse is the failure whenever it happened."""
    r = _enforce(_contra(contradicting_actions=["a1"]), {"deadline": None},
                 [{"action_id": "a1"}], 0.5)
    assert r.status == "contradicted"
    assert r.contradicting_actions == ["a1"]


def test_uncited_contradiction_becomes_unresolved():
    r = _enforce(_contra(), {"deadline": None}, [{"action_id": "a1"}], 0.5)
    assert r.status == "unresolved"


def test_contradiction_on_empty_shortlist_is_no_action_found():
    """Absence of evidence stays absence of evidence, even for the sharpest verdict."""
    r = _enforce(_contra(), {"deadline": None}, [], 0.5)
    assert r.status == "no_action_found"


def test_invented_contradicting_ids_are_stripped():
    r = _enforce(_contra(contradicting_actions=["real", "invented"]), {"deadline": None},
                 [{"action_id": "real"}], 0.5)
    assert r.contradicting_actions == ["real"]


# ── component cap ─────────────────────────────────────────────────────────────

def test_over_decomposed_promises_fall_back_to_one_commitment():
    """The prompt says "never more than five"; a real run returned thirteen.

    A promise split that finely can never be satisfied — `kept` requires every component — so
    it reads as unverified whatever he did. Past the cap we drop to the single framed
    commitment rather than truncating, because there is no reason the first five components
    are the important ones.
    """
    from services.executive.extract import MAX_COMPONENTS, ExtractionResult, frame_statement
    from services.executive.models import Statement

    class _LLM:
        def structured_completion(self, **kw):
            return ExtractionResult(
                is_commitment=True, domain="government_reform", instrument="issue_order",
                object="federal bureaucracy", specificity=0.9, hedge=0.0,
                components=[f"step {i}" for i in range(MAX_COMPONENTS + 8)],
                quote=None,
            )

    st = Statement(id="x", source="agenda47", kind="promise_seed", title="T", date=None,
                   text="t", url="u", fetched_at="n")
    assert frame_statement(_LLM(), st).components == []


def test_components_within_cap_are_kept():
    from services.executive.extract import ExtractionResult, frame_statement
    from services.executive.models import Statement

    class _LLM:
        def structured_completion(self, **kw):
            return ExtractionResult(
                is_commitment=True, domain="defense", instrument="build",
                object="missile shield", specificity=0.9, hedge=0.0,
                components=["Prevent World War Three", "Build an Iron Dome"], quote=None,
            )

    st = Statement(id="x", source="platform", kind="promise_seed", title="T", date=None,
                   text="t", url="u", fetched_at="n")
    assert len(frame_statement(_LLM(), st).components) == 2


# ── `no_action_found` means "we found nothing", not "he did nothing" ─────────

def _cands(*ids):
    return [{"action_id": i, "title": i, "identifier": i, "date": "2025-02-01"} for i in ids]


def test_no_action_found_is_refused_when_on_subject_acts_were_found():
    """The mass-deportation case: the orders were in the shortlist and had been read.

    Answering `no_action_found` there tells a reader our record holds nothing on deportation,
    when in fact it held the deportation orders and the model judged them insufficient. That
    is a false statement about OUR SEARCH, and it is the flattering-to-nobody direction: it
    reads as "nothing happened" rather than "this fell short".
    """
    from services.executive.adjudicate import Adjudication, _enforce

    result = Adjudication(
        status="no_action_found", confidence=0.9, reasoning="None execute a deportation.",
        on_subject_action_ids=["eo-invasion", "eo-borders"])
    out = _enforce(result, {"title": "Largest deportation operation"},
                   _cands("eo-invasion", "eo-borders"), 0.5)

    assert out.status == "in_progress"
    assert "On-subject actions were found" in out.reasoning


def test_on_subject_with_support_becomes_partially_kept_not_in_progress():
    from services.executive.adjudicate import Adjudication, _enforce

    result = Adjudication(
        status="no_action_found", confidence=0.9, reasoning="Falls short.",
        on_subject_action_ids=["eo-1"], supporting_action_ids=["eo-1"])
    out = _enforce(result, {"title": "A promise"}, _cands("eo-1"), 0.5)
    assert out.status == "partially_kept"


def test_genuine_no_action_found_is_left_alone():
    """The guardrail must not manufacture credit. Nothing on-subject stays `no_action_found`."""
    from services.executive.adjudicate import Adjudication, _enforce

    result = Adjudication(status="no_action_found", confidence=0.9,
                          reasoning="Nothing in the shortlist is about this.")
    out = _enforce(result, {"title": "A promise"}, _cands("eo-unrelated"), 0.5)
    assert out.status == "no_action_found"


def test_invented_on_subject_ids_are_stripped_before_the_check():
    """An id the model made up must not be able to flip a status."""
    from services.executive.adjudicate import Adjudication, _enforce

    result = Adjudication(status="no_action_found", confidence=0.9, reasoning="Nothing here.",
                          on_subject_action_ids=["eo-does-not-exist"])
    out = _enforce(result, {"title": "A promise"}, _cands("eo-real"), 0.5)
    assert out.on_subject_action_ids == []
    assert out.status == "no_action_found"


# ── the judge must read the passage that matched, not the document's opening ──

def test_best_passage_finds_relevant_text_late_in_a_long_document():
    """EO 14154 is 31,083 chars and first says "electric vehicle" at char 3,384.

    Fed the document's first 2,500 characters, the adjudicator reported that nothing in the
    shortlist addressed the EV mandate — true of the excerpt it was given, false of the order
    it was naming. There is no reason the provision that fulfils a promise appears early; this
    is the CRS-summary truncation lesson in a second place.
    """
    from services.executive.link import best_passage

    promise = {"title": "Cancel the Electric Vehicle Mandate", "object": "electric vehicle mandate"}
    text = ("preamble about energy policy generally. " * 100          # ~4,000 chars of noise
            + "This order revokes the electric vehicle mandate. "
            + "trailing material. " * 500)
    passage = best_passage(promise, text, max_chars=3000)

    assert "electric vehicle mandate" in passage
    assert len(passage) <= 3000


def test_best_passage_returns_short_documents_whole():
    from services.executive.link import best_passage
    text = "A short order about tariffs."
    assert best_passage({"title": "tariffs", "object": "tariffs"}, text) == text


def test_best_passage_falls_back_to_the_opening_when_nothing_matches():
    """A document with no overlap should still show its purpose clause, not an arbitrary slice."""
    from services.executive.link import best_passage
    text = "zzz " * 2000
    out = best_passage({"title": "unrelated promise", "object": "immigration"}, text,
                       max_chars=500)
    assert out == text[:500]


def test_best_passage_handles_empty_text():
    from services.executive.link import best_passage
    assert best_passage({"title": "x", "object": "y"}, "") == ""
