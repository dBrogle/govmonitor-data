"""Frame actions into the same `CommitmentFrame` vocabulary as promises — E5.

This is the other half of the bridge across the measured vocabulary gap. A promise says "drill
baby drill"; the government record says "Declaring a National Energy Emergency". Neither
retrieves the other. Once BOTH are frames — domain, instrument, object in neutral policy
vocabulary — a plain structured filter plus lexical search finds the right candidates, with no
vector store and no per-pair model call.

Framed from TITLE ONLY, deliberately:
  - federalregister.gov blocks bulk full-text scraping (and serves the block page as HTTP 200),
    so we do not have the text and should not try to get it in bulk.
  - FR titles are unusually descriptive — they are written to say what the order does.
  - Framing 693 x ~10k chars would cost more than the rest of the pipeline combined, to
    describe boilerplate.
Full text is pulled only for the handful of candidates that reach adjudication.

Cheap model: mapping a title onto a controlled vocabulary is linguistic work, not political
judgment.
"""

from pydantic import BaseModel

from .frames import CommitmentFrame, Domain, Instrument
from .llm import call_structured
from .models import Action

SYSTEM_PROMPT = """\
You classify official acts of the US executive branch into a fixed vocabulary.

You are given the TITLE of a real government document — an executive order, proclamation,
presidential memorandum, notice, determination, or an act of Congress signed into law — plus
its type. Describe what the act DOES.

`object` must be written in NEUTRAL POLICY VOCABULARY describing the subject matter, the same
way you would describe a campaign promise about the same subject. This is what allows an act
and a promise about it to be matched:
    "Declaring a National Energy Emergency"          -> "domestic oil and gas production"
    "Ending the Weaponization of the Federal Government" -> "politically motivated federal
                                                            investigations"
    "Protecting Women's Sports"                      -> "transgender participation in women's
                                                          athletics"

`instrument` is HOW the act works, not its subject. A proclamation that imposes tariffs is
`impose_tariff`, not `issue_order`. A bill signed into law is `sign_legislation`. An order
removing officials or abolishing an office is `fire`. An order cutting agency budgets or
withholding funds is `defund`.

Ceremonial documents — commemorative proclamations, national observance months, days of
remembrance, flag displays — are real acts but carry no policy content. Give them domain
`other` and instrument `other`, and set `substantive` to false. Everything with genuine policy
effect is `substantive` true.

Set `hedge` to 0.0 and `specificity` to 1.0: an act that happened is neither hedged nor vague.
"""


class ActionFrame(CommitmentFrame):
    substantive: bool = True


def build_user_prompt(action: Action) -> str:
    parts = [f"DOCUMENT TYPE: {action.instrument}", f"TITLE: {action.title}"]
    if action.identifier:
        parts.append(f"IDENTIFIER: {action.identifier}")
    if action.date:
        parts.append(f"DATE: {action.date}")
    # Present when a later stage has already pulled it; almost always absent by design.
    if action.text:
        parts.append(f"\nTEXT (excerpt):\n{action.text[:4000]}")
    return "\n".join(parts)


def frame_action(llm, action: Action, retries: int = 2) -> dict:
    """{action_id, frame|None, substantive, reject_reason|None}.

    A transient failure is reported on the row; a terminal refusal raises and aborts the run,
    because thousands of actions each "failing to frame" hides the one cause worth reading.
    """
    result = call_structured(llm, SYSTEM_PROMPT, build_user_prompt(action),
                             ActionFrame, retries=retries)
    if not result:
        return {"action_id": action.id, "frame": None, "substantive": False,
                "reject_reason": f"framing failed: {result}"}

    frame = {k: v for k, v in result.model_dump().items()
             if k in CommitmentFrame.model_fields}
    return {"action_id": action.id, "frame": frame, "substantive": result.substantive,
            "reject_reason": None}
