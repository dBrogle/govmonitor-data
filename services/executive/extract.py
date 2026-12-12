"""Turn a promise seed into a `CommitmentFrame` — E3's LLM half.

This is LINGUISTIC work, not political judgment: "is this a commitment to a future act, and
what act, on what, by when". It therefore runs on the cheap model. The two calls that ARE
politically consequential — the specificity gate that decides which promises reach the ledger,
and the kept/broken adjudication — run on grok, in later stages.

The single most important instruction in the prompt is that `object` must be written in
**policy vocabulary, not campaign phrasing**. That is what bridges the measured vocabulary gap
("drill baby drill" → "expand domestic oil and gas production"), and without it the retrieval
in E6 has nothing to work with.
"""

from ..executive.frames import CommitmentFrame, FramedStatement
from .llm import call_structured
from .models import Statement

# Above this, a promise has been split into a plan's steps rather than separate commitments.
MAX_COMPONENTS = 5

SYSTEM_PROMPT = """\
You analyze political campaign material and extract concrete commitments.

You will be given ONE document from a presidential campaign: a party-platform plank, a policy
page, or a speech excerpt. Decide whether it contains a COMMITMENT TO A FUTURE ACT by the
candidate, and if so, describe that act in a structured form.

A COMMITMENT is a statement that the candidate will personally cause something to happen if
elected: "I will sign", "we will build", "on day one I will order", "my administration will
end".

SOME PROMISES BUNDLE SEVERAL DISTINCT COMMITMENTS, and you must capture those in `components`:

  "Prevent World War Three, Restore Peace in Europe and in the Middle East, and Build a Great
   Iron Dome Missile Defense Shield Over Our Entire Country"

That is FOUR separate commitments — they are fulfilled by DIFFERENT acts and can be kept or
broken independently, so `components` lists four.

BUT DO NOT SPLIT A SINGLE COMMITMENT INTO ITS DETAILS. This is the more common mistake and it
does real damage. A component must be a separately checkable commitment, not a target, an
example, or a step in one plan:

  "Cut Federal Funding for Any School Pushing Critical Race Theory, Radical Gender Ideology,
   and Other Inappropriate Racial, Sexual, or Political Content"

That is ONE commitment — cut school funding over curriculum content — with a LIST OF TARGETS.
One executive order satisfies the whole thing. Splitting it into five components ("cut funding
for CRT", "cut funding for gender ideology", ...) makes it impossible to satisfy and reports a
kept promise as unverified.

Likewise, a policy page that describes ONE plan in a dozen implementation steps is ONE
commitment. Ask: "would a reader say he broke this promise if only this piece were missing?"
If not, it is detail — fold it in.

Prefer FEWER components. Most promises have one. Never emit more than five: if you find
yourself listing more, you are describing a single plan's steps, not separate promises.

Then set the frame fields (`domain`, `instrument`, `object`) to describe the LARGEST or most
central component, which is what we use to find candidate actions. But the frame is a search
key, not the promise — `components` is the promise, and every one of them will be judged.

If the document really contains only one commitment, `components` holds that single item.

NOT commitments — reject these:
  - Attacks on opponents, or descriptions of problems, with no stated remedy.
  - Claims about the past or present ("inflation is the worst in history").
  - Vague aspirations with no act attached ("we will be respected again").
  - Someone else's action ("Congress should pass...") unless he says he will drive it.

IMPORTANT — PARTY PLATFORM PLANKS. When SOURCE TYPE is `platform`, the document is one plank
from the candidate's official list of "Promises to the American People". A plank IS a formal
campaign promise by definition, even though it is only a sentence long and has no elaboration.
NEVER reject a platform plank on the grounds that it is short, or that it "is only a title".
Frame the act the promise plainly implies ("SEAL THE BORDER" -> border security enforcement).
Only fall back to `achieve_outcome` when the plank truly names an end-state with no
conceivable governmental act behind it.

CRITICAL — the `object` field must be written in NEUTRAL POLICY VOCABULARY, not the
campaign's phrasing. This is what lets us match a promise to the government document that
fulfils it, and those documents never use campaign language:
    "drill baby drill"            -> "domestic oil and gas production"
    "seal the border"             -> "border security enforcement and barrier construction"
    "end the weaponization"       -> "politically motivated federal investigations"
    "keep men out of women's sports" -> "transgender participation in women's athletics"

Scoring two fields honestly matters more than filling them in:
  - `hedge`: 0.0 for a flat commitment ("I will sign this on day one"), 1.0 for pure
    aspiration ("we'd love to look at that someday").
  - `specificity`: this measures whether a specific GOVERNMENT ACT could plausibly confirm or
    refute the promise. It does NOT measure how long or detailed the document is — a one-line
    plank can score 1.0.
      Ask: "could I point at an executive order, a signed bill, a veto or a named operation and
      say this promise was kept or broken?"
        "End the weaponization of government against the American people" -> HIGH (~0.8): an
            executive order restricting politically motivated federal investigations would
            plainly confirm it.
        "Build a missile defense shield" -> HIGH: a construction/procurement order confirms it.
        "Keep men out of women's sports" -> HIGH: an order on athletics eligibility confirms it.
        "Unite our country and bring it to new and record levels of success" -> ~0.0: no act
            could ever confirm or refute this.
        "End inflation" -> LOW (~0.2): an outcome measured by statistics, not settled by an act.
    Score honestly in both directions. Do not inflate a genuine end-state, and do not deflate a
    checkable promise just because it was stated briefly.

Use instrument `achieve_outcome` ONLY when the document names a desired end-state with no
mechanism at all. Never invent an instrument that the document does not state.

Also return `quote`: a VERBATIM sentence from the document, copied exactly, that states the
commitment. Prefer the candidate's own first-person words where the document contains them.
Do not paraphrase, correct, or trim mid-sentence — this is shown to readers as the receipt.
"""


def build_user_prompt(statement: Statement) -> str:
    """One document, with his own words marked when the source separates them.

    Agenda47 pages carry a campaign-written third-person summary AND a first-person
    transcript; flagging which is which lets the model prefer a quote we can actually
    attribute to him.
    """
    parts = [f"TITLE: {statement.title}"]
    if statement.date:
        parts.append(f"DATE: {statement.date}")
    parts.append(f"SOURCE TYPE: {statement.source}")

    if statement.verbatim_text and statement.verbatim_text != statement.text:
        summary = statement.text.split("TRANSCRIPT")[0].strip()
        parts.append(f"\nCAMPAIGN DESCRIPTION (third person, about him):\n{summary[:6000]}")
        parts.append(f"\nHIS OWN WORDS (verbatim transcript):\n{statement.verbatim_text[:8000]}")
    else:
        parts.append(f"\nDOCUMENT:\n{statement.text[:12000]}")

    return "\n".join(parts)


class ExtractionResult(CommitmentFrame):
    """The frame, plus the receipt and an explicit rejection path.

    `is_commitment` is a required field rather than an inferred one so the model has to make
    the reject call deliberately — given a schema of frame fields, a model asked to "return
    null if not applicable" will cheerfully invent a frame instead.
    """

    is_commitment: bool
    # Every distinct commitment in the promise, not just the framed one. Without this a
    # four-part platform plank gets graded on whichever part is easiest to satisfy: the
    # "Prevent World War Three / Restore Peace / Build an Iron Dome" plank was marked KEPT on
    # the strength of one missile-defense order, with the two peace commitments silently
    # dropped at framing time and never judged at all.
    components: list[str]
    quote: str | None = None
    reject_reason: str | None = None


def frame_statement(llm, statement: Statement, retries: int = 2) -> FramedStatement:
    """Frame one seed. A transient failure is recorded on the row rather than thrown.

    Retries because structured output occasionally comes back as malformed JSON, and losing a
    seed to that would silently shrink the candidate pool.

    One failure is NOT recorded on the row: a terminal refusal (bad key, no credit) raises out
    of `call_structured` and aborts the run. Recording that per-row would tell us 68 seeds
    "failed to extract" when the real answer is one empty account.
    """
    result = call_structured(llm, SYSTEM_PROMPT, build_user_prompt(statement),
                             ExtractionResult, retries=retries)
    if not result:
        return FramedStatement(statement_id=statement.id, frame=None,
                               reject_reason=f"extraction failed: {result}")

    if not result.is_commitment:
        return FramedStatement(statement_id=statement.id, frame=None,
                               reject_reason=result.reject_reason or "not a commitment")

    frame = CommitmentFrame(**{k: v for k, v in result.model_dump().items()
                               if k in CommitmentFrame.model_fields})
    quote = result.quote
    # A "verbatim" quote the model actually paraphrased is worse than no quote — it would be
    # shown to readers as his words. Verify it appears in the source before trusting it.
    if quote and not _appears_in(quote, statement):
        quote = None
    # Enforce the component cap in CODE, not just in the prompt. The prompt says "never more
    # than five"; a real run came back with thirteen. A promise split that finely can never be
    # satisfied — every component must be met for `kept` — so it reads as unverified no matter
    # what he did.
    #
    # Past the cap we don't truncate to an arbitrary five, because there is no reason the first
    # five are the important ones. A page yielding that many "commitments" is describing ONE
    # plan in implementation steps, which is precisely the case the prompt warns about, so we
    # fall back to the single framed commitment and let the frame carry it.
    components = result.components or []
    if len(components) > MAX_COMPONENTS:
        components = []

    return FramedStatement(statement_id=statement.id, frame=frame, quote=quote,
                           components=components)


def _appears_in(quote: str, statement: Statement) -> bool:
    """Whitespace-insensitive containment check against the source text."""
    norm = lambda s: " ".join(s.split()).lower()
    haystack = norm(statement.text + " " + (statement.verbatim_text or ""))
    return norm(quote) in haystack
