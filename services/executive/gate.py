"""The checkability gate — decides which promises are eligible for the ledger.

Runs on **grok**, not the cheap model, and that is a deliberate rule rather than a cost
decision. Framing a promise is linguistic work; deciding *which* promises appear on a ledger
titled "kept vs. broken" is editorially consequential. A model that systematically down-ranked
the promises he broke would be bias, not a saving. So the gate that governs inclusion runs on
the same politically-aligned model as the adjudication itself.

E3's cheap-model `specificity` is a hint that orders the queue. This is the authority.
"""

from pydantic import BaseModel, Field

from .llm import LlmFailure, call_structured

GATE_SYSTEM = """\
You decide whether a campaign promise can be fairly judged "kept" or "broken" against the
public record of what a president actually did in office.

The record available to us is: executive orders, proclamations, presidential memoranda,
notices and determinations, and legislation signed into law.

Answer ONE question: could a specific, citable government act plausibly confirm or refute this
promise?

CHECKABLE (answer true):
  - Promises to take an act: sign a bill, issue an order, impose tariffs, deport, pardon,
    withdraw from an agreement, build something, fire or appoint someone.
  - Promises to STOP or PREVENT something, where a contrary act would break it. "Protect
    Social Security and Medicare with no cuts" is checkable: signing a bill that cuts them
    breaks it, and the absence of such an act over a full term supports keeping it. Do not
    reject a promise merely because it is phrased negatively.
  - Promises whose wording is grand but whose substance is an act. "Seal the border" is
    checkable via border enforcement orders.

NOT CHECKABLE (answer false):
  - Pure end-states measured by statistics rather than settled by any act: "end inflation",
    "build the greatest economy in history", "make America affordable again". These are
    real promises, but they belong to a separate fact-checking surface, not this ledger.
  - Unfalsifiable aspirations: "unite our country", "make America respected again".
  - Statements that are attacks, complaints or predictions rather than commitments.

Be even-handed. Do not judge a promise unlikely to be kept as unfalsifiable, and do not
stretch a vague slogan into something checkable so it can be scored. Getting this wrong in
either direction biases which promises the public sees.

`why` must be one short sentence naming the kind of act that would settle it (or explaining
why none could).
"""


class GateVerdict(BaseModel):
    checkable: bool
    why: str = Field(description="One sentence: the act that would settle this, or why none could")
    # Re-scored here rather than inherited: this model, not the cheap one, is the authority.
    specificity: float = Field(ge=0.0, le=1.0)


def gate_promise(llm, title: str, frame_object: str, instrument: str,
                 quote: str | None, retries: int = 2) -> GateVerdict | LlmFailure:
    """Authoritative checkability call.

    Retry and terminal-error policy lives in `llm.call_structured`, shared with every other
    stage. That sharing is the point: this function used to carry its own copy, and the copies
    had drifted apart — which is how a 402 on an empty account came back as "the gate is
    unreliable" instead of "the account has no credit".

    Returns a falsy `LlmFailure` when retries are exhausted, so callers may keep writing
    `if verdict:`. A terminal refusal raises instead, and aborts the run.
    """
    user = "\n".join([
        f"PROMISE: {title}",
        f"WHAT IT ACTS ON: {frame_object}",
        f"HOW IT WOULD BE DONE: {instrument}",
        f"IN HIS WORDS: {quote}" if quote else "",
    ]).strip()
    return call_structured(llm, GATE_SYSTEM, user, GateVerdict, retries=retries)
