"""Decide whether a promise was kept — E7. The one genuinely political judgment, on grok.

Everything upstream prepares evidence; this is where a verdict gets attached to a person's
name. Three guardrails are built into the prompt and enforced again in code afterwards,
because each targets a specific way this feature could libel someone or mislead a reader:

  1. `no_action_found` is NOT `broken`. A missing match can mean he broke the promise, or that
     he used an instrument we do not collect — agency rules, DOJ decisions, diplomacy, and
     (a known gap) vetoes. Reporting "we found nothing" as "he lied" is the single worst error
     available here.
  2. **No explicit deadline + not done yet = `in_progress`, never `broken`.** Without this the
     ledger drifts into "everything not yet finished is a lie", which is neither true nor fair
     partway through a term.
  3. **Negative promises are kept by absence.** "Protect Social Security with no cuts" is kept
     by NOT signing cuts. For these, an empty candidate list is EVIDENCE OF KEEPING, and the
     logic inverts — which is exactly backwards from guardrail 1, so the prompt must be told
     which kind of promise it is looking at.

`kept` is a first-class outcome here, not the absence of a finding. A ledger that can only
find fault is not doing the job.

WHY `contradicted` RARELY FIRES, and why that is mostly honest. A run over the full ledger
returned zero contradictions. That is largely a property of the corpus, not a broken detector:

  - The ledger is 30 campaign promises, and 29 of them are AFFIRMATIVE ("drill", "deport",
    "cut taxes"). An affirmative promise is failed by inaction, which is `no_action_found` or
    `in_progress` — not by a contrary act. Only one row ("Protect Social Security and Medicare
    with No Cuts") is a preservation pledge, the kind where a contrary act IS the finding.
  - The action corpus is his OWN orders and the bills he signed. A president contradicting his
    own campaign promise through his own instruments is genuinely rarer than simply not
    getting to it.

So the expected yield is near zero rows, and a detector that produced more would more likely
be over-reaching than perceptive. Vetoes were the obvious missing source; that was measured
and is a dead end (two vetoes this term, both local land-and-water bills — see
`sources/congress_actions.py`). If we want hypocrisy detection with real yield, it needs a
corpus this pipeline does not collect — in-office STATEMENTS checked against actions — which
is a deliberate scope exclusion, not an oversight.
"""

from typing import Literal

from pydantic import BaseModel, Field

from .llm import call_structured

Status = Literal["kept", "partially_kept", "broken", "in_progress", "stalled",
                 "no_action_found", "unresolved",
                 # He did the OPPOSITE of what he promised, with a cited act proving it. Kept
                 # distinct from `broken` (a missed deadline or an abandoned promise) because
                 # "he never got to it" and "he did the reverse" are different claims about a
                 # person, and only the second is hypocrisy. The prompt's two definitions used
                 # to OVERLAP — both said "he did the OPPOSITE" — which gave the model two
                 # labels for one situation and no way to choose between them.
                 "contradicted"]

ADJUDICATE_SYSTEM = """\
You judge whether a president kept a specific campaign promise, using only the official record
of what he did in office.

You are given: the promise (in his own words), whether it set a deadline, and a shortlist of
candidate government actions retrieved for it. The shortlist is produced by an automated
search and MAY CONTAIN NOTHING RELEVANT. Saying so is a correct and valuable answer.

FIRST, BEFORE CHOOSING A STATUS: check for CONTRADICTION.

Read the candidate actions asking "does any of these cut AGAINST what he promised?", not only
"does any of these fulfil it". Retrieval finds acts on the same SUBJECT, so an act that
reverses a promise sits in the same shortlist as one that keeps it — but you will only notice
it if you look. Put every such act in `contradicting_actions`.

This matters most for promises to NOT do something, or to protect something from change. "No
cuts to Social Security" is contradicted by signing a bill that cuts them. "Protect free
speech" is contradicted by an order restricting it. For those promises the contradiction check
IS the check — there is no fulfilling act to find, only a contrary one.

Be exact about what counts. A contradiction is an act doing the reverse of the promise on the
same subject — not a policy you consider unwise, not an act that falls short of the promise
(that is `partially_kept`), and not an unrelated act in the same policy area.

Choose exactly one status:

  kept            — an action plainly does what he promised.
  contradicted    — he did the OPPOSITE. An act cuts directly against the promise: he signed
                    the thing he pledged to block, revoked the thing he pledged to protect,
                    funded what he pledged to defund. This is the strongest finding available
                    and it REQUIRES a cited action.
  partially_kept  — an action does part of it, or does it for some people/cases but not the
                    scope promised. This is common; prefer it over stretching to `kept`.
  broken          — an explicit deadline he set passed with nothing done, or he abandoned
                    the promise outright. NOT for doing the reverse — that is
                    `contradicted`, which is a different and stronger finding.
  in_progress     — steps have been taken toward it but it is not finished.
  stalled         — it was attempted and then blocked, reversed, or abandoned.
  no_action_found — nothing in the shortlist is even ON THE SUBJECT of this promise.
  unresolved      — the evidence is real but genuinely ambiguous.

BEFORE THE STATUS, ANSWER A SEPARATE QUESTION: which candidate acts are ON THE SUBJECT of
this promise? Put their ids in `on_subject_action_ids`. An act is on-subject if it addresses
the same policy area and object — EVEN IF it falls short of keeping the promise, is a first
step, or is only a directive to study or plan. This is a question about topic, not about
sufficiency, and you answer it before deciding whether he kept his word.

This exists because of a specific, repeated error. `no_action_found` means "nothing here is
even about this". It does NOT mean "nothing here FULFILS this". Asked about "carry out the
largest deportation operation in history", a shortlist containing orders titled "Protecting
the American People Against Invasion" and "Securing Our Borders" was called
`no_action_found` — which told a reader we found nothing on deportation, when we had found
the deportation orders and judged them insufficient. Those are different claims, and only one
of them was true.

If acts are on-subject but fall short, the answer is `partially_kept` (some of it done),
`in_progress` (steps taken, not finished), or `unresolved` (genuinely unclear) — never
`no_action_found`.

RULES YOU MUST FOLLOW — each exists because breaking it produces a false accusation:

1. `no_action_found` is NOT `broken`. Our record covers executive orders, proclamations,
   memoranda, notices, determinations and signed legislation. It does NOT cover agency rules,
   enforcement decisions, diplomacy, personnel choices, or vetoes. If nothing here matches,
   answer `no_action_found` — never `broken`. "We did not find it" is not "he did not do it".

2. If the promise set NO explicit deadline and simply has not happened yet, answer
   `in_progress`, NEVER `broken`.

2b. LATE IS NOT BROKEN. If he promised something "on Day One" and did it in April instead, he
   DID IT. Answer `kept` (say in your reasoning that it came after the stated deadline) —
   never `broken`. A missed deadline on a promise whose substance was delivered is a timing
   failure, not a broken promise, and reporting it as broken tells a reader he never acted
   when he did. `broken` on a deadline is only for a deadline that passed with the substance
   NEVER delivered, or with a contrary action taken.

2c. `broken` REQUIRES CITING AT LEAST ONE ACTION in `supporting_action_ids` — the contrary
   action, or the action that falls short. An accusation a reader cannot check against a
   document is not something we will publish. If you cannot cite one, the honest answer is
   `no_action_found` or `unresolved`.

3. NEGATIVE PROMISES INVERT THE LOGIC. When the promise is to NOT do something, or to protect
   something from change ("no cuts to Social Security", "no changes to the retirement age"),
   it is kept by the ABSENCE of a contrary action. For these, an empty or irrelevant shortlist
   SUPPORTS `kept` — you are looking for an action that would BREAK it. Say so in your
   reasoning. You will be told when a promise is negative.

4. Give credit where it is due. If an action does what he said, answer `kept` plainly. Do not
   hedge toward `partially_kept` out of caution, and do not let disapproval of a policy make
   you reluctant to record that he did what he promised. Equally, do not inflate a loosely
   related action into `kept`.

4b. JUDGE THE SUBSTANCE, NOT THE INSTRUMENT. A promise is about an outcome, and a president
   has several lawful routes to most outcomes. If he promised to "sign the Reciprocal Trade
   Act" and instead imposed reciprocal tariffs by executive order, he delivered the substance
   by another route — that is `kept` or `partially_kept`, and you should say in your reasoning
   that the instrument differed. It is NOT `no_action_found`.
   `no_action_found` means the SUBJECT MATTER is absent from the shortlist, not that the legal
   vehicle differs from the one he named. Reporting a delivered promise as "no action found"
   because it arrived as an order rather than a statute denies him credit he is owed.

5. Judge only against the promise as stated. Not whether the policy is good, wise, legal, or
   effective.

6. JUDGE EVERY COMPONENT. Many promises bundle several distinct commitments, and you will be
   given them as a numbered list. You must assess EACH one and say what you found for each.
      - `kept` ONLY if every component is satisfied.
      - `partially_kept` if some are and others are not — this is the correct answer for most
        bundled promises, and you should reach for it rather than letting one satisfied
        component carry the whole promise.
      - If a component is an OUTCOME that no executive act can settle ("prevent World War
        Three", "restore peace in Europe"), say so explicitly and do not treat the promise as
        fully kept on the strength of the components that were acts.
   Marking a four-part promise `kept` because one part was done overstates the record. This
   has happened, and it is the error most likely to make this ledger look dishonest.

`supporting_action_ids` must list ONLY actions you actually relied on, by their given id.
Leave it empty when there are none.

`contradicting_actions` lists ids of acts that cut AGAINST the promise, with the same rigour:
only acts you could defend to a sceptical reader as doing the reverse. Leave it empty when
there are none — an empty list is the common and correct answer, and for a promise to leave
something alone it is EVIDENCE THE PROMISE WAS KEPT.

`reasoning` is one or two sentences a sceptical reader could check against the cited actions.
`confidence` is 0.0-1.0: how sure you are of the STATUS, given this evidence.
"""


class Adjudication(BaseModel):
    status: Status
    reasoning: str = Field(
        description="One or two checkable sentences. For a bundled promise, say what you "
                    "found for EACH component.")
    components_met: list[str] = Field(
        default_factory=list,
        description="Components satisfied by a cited action; empty if none or not bundled.")
    components_unmet: list[str] = Field(
        default_factory=list,
        description="Components with no supporting action, or that no act could settle.")
    contradicting_actions: list[str] = Field(
        default_factory=list,
        description="Ids of acts that do the OPPOSITE of the promise. Empty when there are "
                    "none, which is the common answer.")
    contradiction_note: str | None = Field(
        default=None,
        description="One sentence on what the contradicting act does, if any.")
    on_subject_action_ids: list[str] = Field(
        default_factory=list,
        description="Ids of candidate acts ON THE SAME SUBJECT as the promise, INCLUDING ones "
                    "that fall short of keeping it. Answered before, and independently of, "
                    "whether the promise was kept.")
    supporting_action_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


def build_user_prompt(promise: dict, candidates: list[dict], is_negative: bool) -> str:
    lines = [
        f"PROMISE: {promise['title']}",
    ]
    components = [c for c in (promise.get("components") or []) if c.strip()]
    if len(components) > 1:
        lines.append("\nTHIS PROMISE BUNDLES " f"{len(components)} DISTINCT COMMITMENTS. "
                     "Assess EVERY one; `kept` requires all of them:")
        lines += [f"  {i}. {c}" for i, c in enumerate(components, 1)]
        lines.append("")
    lines += [
        f"WHAT IT ACTS ON: {promise['object']}",
        f"HOW HE SAID IT WOULD BE DONE: {promise['instrument']}",
        f"DEADLINE HE SET: {promise['deadline'] or 'none stated'}",
    ]
    if promise.get("quote"):
        lines.append(f"IN HIS WORDS: \"{promise['quote']}\"")
    for r in (promise.get("receipts") or [])[:3]:
        lines.append(f"ALSO SAID [{r['date']}]: \"{r['quote']}\"")

    if is_negative:
        lines.append(
            "\nNOTE: this is a NEGATIVE promise — a pledge NOT to do something, or to leave "
            "something unchanged. It is kept by the ABSENCE of a contrary action. Look for an "
            "action that would BREAK it; if there is none, that supports `kept`."
        )

    lines.append(f"\nTERM BEGAN: {promise.get('term_start', 'unknown')}")
    lines.append(f"TODAY: {promise.get('as_of', 'unknown')}")

    if candidates:
        lines.append(f"\nCANDIDATE ACTIONS ({len(candidates)}), most similar first:")
        for c in candidates:
            ident = c.get("identifier") or c["action_id"]
            lines.append(f"\n  id: {c['action_id']}")
            lines.append(f"  {ident} [{c['date']}] {c['title']}")
            lines.append(f"  type: {c['instrument']}  subject: {c['object']}")
            if c.get("excerpt"):
                # No truncation here. The caller has already chosen a passage sized for this
                # prompt (`link.best_passage`); cutting it again halved it, and a second,
                # invisible limit in a different module is exactly how the first one — the
                # 2,500-character head that hid EO 14154's EV-mandate clause — went unnoticed.
                lines.append(f"  text: {c['excerpt']}")
    else:
        lines.append("\nCANDIDATE ACTIONS: none were retrieved.")

    return "\n".join(lines)


# Statuses that assert he failed. Reaching one of these requires either a passed deadline or a
# cited contrary action — checked in code, not just asked for in the prompt.
ACCUSATORY = {"broken", "contradicted"}


def adjudicate(llm, promise: dict, candidates: list[dict], *, is_negative: bool,
               confidence_floor: float = 0.5) -> Adjudication:
    """Judge one promise. A transient failure becomes `unresolved` rather than raising.

    `unresolved` is the right landing place for a failed call — it asserts nothing about him,
    which is the whole point. But it was previously the landing place for EVERY failure,
    including a terminal one, so an empty account produced thirty rows reading "adjudication
    failed" and no indication that one billing problem caused all thirty. `call_structured`
    raises on those and retries the rest, which this call site did not do at all.
    """
    result = call_structured(llm, ADJUDICATE_SYSTEM,
                             build_user_prompt(promise, candidates, is_negative),
                             Adjudication)
    if not result:
        return Adjudication(status="unresolved", confidence=0.0,
                            reasoning=f"adjudication failed: {result}")

    return _enforce(result, promise, candidates, confidence_floor)


def _enforce(result: Adjudication, promise: dict, candidates: list[dict],
             floor: float) -> Adjudication:
    """Re-check the guardrails in code.

    The prompt asks for them; this makes them true. A model that drifts on an accusatory
    verdict should be corrected by the pipeline, not trusted because it was instructed once.
    """
    valid = {c["action_id"] for c in candidates}
    result.supporting_action_ids = [i for i in result.supporting_action_ids if i in valid]
    result.contradicting_actions = [i for i in result.contradicting_actions if i in valid]
    result.on_subject_action_ids = [i for i in result.on_subject_action_ids if i in valid]

    # `no_action_found` is a claim about our RECORD ("we found nothing about this"), not about
    # him ("he did nothing about this"). The model conflated the two: on the mass-deportation
    # promise it answered `no_action_found` while the shortlist held the deportation orders,
    # which it had read and judged insufficient. That tells a reader we searched and came up
    # empty, when in truth we searched, found the acts, and thought they fell short.
    #
    # Enforced here rather than trusted to the prompt because the two readings produce
    # identical-looking rows, so the error is invisible on the page.
    if result.status == "no_action_found" and result.on_subject_action_ids:
        result.status = "in_progress" if not result.supporting_action_ids else "partially_kept"
        result.reasoning = (
            f"On-subject actions were found ({len(result.on_subject_action_ids)}) but judged "
            f"short of the promise, so this is not recorded as 'no action found'. "
            + result.reasoning
        )

    # A bundled promise cannot be `kept` on a subset. This is enforced in code because the
    # failure mode is silent and flattering: one easy component carries the whole row.
    components = [c for c in (promise.get("components") or []) if c.strip()]
    if len(components) > 1 and result.status == "kept" and result.components_unmet:
        result.status = "partially_kept"
        result.reasoning = (
            f"Recorded as partly kept: {len(result.components_unmet)} of {len(components)} "
            f"commitments in this promise are not established "
            f"({'; '.join(result.components_unmet[:3])}). " + result.reasoning
        )

    if result.status in ACCUSATORY:
        # Guardrail 1: an empty shortlist is absence of evidence, not evidence of failure.
        if not candidates:
            result.status = "no_action_found"
            result.reasoning = (
                "No candidate actions were retrieved, so we cannot say he failed — only that "
                "we found nothing. " + result.reasoning
            )
        # Guardrail 2: no deadline, no contrary action cited -> cannot assert failure.
        #
        # Applies to `broken` only. A CONTRADICTION needs no deadline: doing the reverse of
        # what you promised is the failure itself, whenever it happened. Its evidence also
        # lives in `contradicting_actions`, not `supporting_action_ids`, so this check would
        # have downgraded a well-cited contradiction to "in progress".
        elif (result.status == "broken" and not promise.get("deadline")
              and not result.supporting_action_ids):
            result.status = "in_progress"
            result.reasoning = (
                "No explicit deadline was set and no contrary action was cited, so this is "
                "recorded as in progress rather than broken. " + result.reasoning
            )
        # Guardrail 4: an UNCITED accusation. The model reached an accusatory verdict while
        # naming no document a reader could check — this actually happened, on a drug-pricing
        # promise whose reasoning referenced two real EOs it then failed to cite. Publishing
        # that would assert he failed while pointing at nothing.
        #
        # Either list counts as a citation: `broken` is evidenced by a supporting act that
        # falls short, `contradicted` by an act doing the reverse.
        elif not (result.supporting_action_ids or result.contradicting_actions):
            result.status = "unresolved"
            result.reasoning = (
                "Recorded as unresolved rather than broken: no specific action was cited, so "
                "the finding cannot be checked against a document. " + result.reasoning
            )

    # Guardrail: a low-confidence verdict is not a verdict. Never let an uncertain call be
    # published as an accusation.
    if result.confidence < floor and result.status != "no_action_found":
        result.reasoning = (
            f"Confidence {result.confidence:.2f} is below the floor; recorded as unresolved. "
            + result.reasoning
        )
        result.status = "unresolved"

    return result
