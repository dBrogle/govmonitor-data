"""The `CommitmentFrame` — the shared representation that makes promise→action matching work.

The problem this solves, measured rather than assumed: the Federal Register full-text index
returns the right executive order at **rank 1** for "national energy emergency" and **nothing
useful** for "drill baby drill" — the same act. Promises are phrased in campaign vocabulary,
actions in legal vocabulary, and no amount of clever retrieval bridges that gap directly.

So we never retrieve using a promise's own words. Both sides are normalized into this frame
first, and matching happens on the frame. That makes linking cheap (a structured prefilter
before any search), tunable (each field is a separate lever), and — most important —
**auditable**: a human can read why two things were matched.

The vocabularies here are OWNED BY THIS FEATURE. They are deliberately NOT the congressional
`TOPICS`, which are −1..+1 left/right stance axes for scoring bills. A commitment is not a
point on an axis; it is "do X to Y by Z". Different question, different vocabulary.
"""

from enum import Enum

from pydantic import BaseModel, Field


class Domain(str, Enum):
    """Policy area. Broad on purpose — this is a retrieval prefilter, not a taxonomy."""

    IMMIGRATION = "immigration"
    TRADE = "trade"
    ENERGY = "energy"
    TAXATION = "taxation"
    ECONOMY = "economy"                  # inflation, jobs, manufacturing, cost of living
    HEALTHCARE = "healthcare"
    EDUCATION = "education"
    CRIME = "crime"                      # policing, cartels, gangs, drugs
    DEFENSE = "defense"                  # military strength, missile defense
    FOREIGN_POLICY = "foreign_policy"    # wars, alliances, diplomacy
    GOVERNMENT_REFORM = "government_reform"   # deep state, weaponization, civil service
    ELECTIONS = "elections"
    CIVIL_LIBERTIES = "civil_liberties"  # speech, guns, religion
    SOCIAL_POLICY = "social_policy"      # gender, sports, family
    ENTITLEMENTS = "entitlements"        # social security, medicare
    HOUSING = "housing"
    TECHNOLOGY = "technology"
    ENVIRONMENT = "environment"
    OTHER = "other"


class Instrument(str, Enum):
    """HOW the executive would do it.

    Jurisdiction-generic by construction: a governor also signs legislation, issues orders,
    vetoes, pardons, appoints and fires. That is what lets a governor drop in behind this
    pipeline without touching any stage.

    This is the field that does the heavy lifting in matching. Domain alone is far too coarse
    — "immigration" covers both a deportation operation and a birthright-citizenship order,
    which are satisfied by completely different acts.
    """

    ISSUE_ORDER = "issue_order"                    # executive order / proclamation / memo
    SIGN_LEGISLATION = "sign_legislation"
    VETO = "veto"
    IMPOSE_TARIFF = "impose_tariff"
    SANCTION = "sanction"
    WITHDRAW_FROM_AGREEMENT = "withdraw_from_agreement"
    NEGOTIATE = "negotiate"                        # deals, peace talks, treaties
    DEPORT = "deport"
    PROSECUTE = "prosecute"                        # investigate, indict, "lock up"
    PARDON = "pardon"
    APPOINT = "appoint"
    FIRE = "fire"                                  # remove officials, dismantle agencies
    FUND = "fund"
    DEFUND = "defund"
    DEREGULATE = "deregulate"
    BUILD = "build"                                # physical projects: wall, dome, cities
    DECLARE_EMERGENCY = "declare_emergency"
    DESIGNATE = "designate"                        # terrorist orgs, national monuments
    ACHIEVE_OUTCOME = "achieve_outcome"            # see below
    OTHER = "other"


# ACHIEVE_OUTCOME is the honest escape hatch, and it earns its place as a *signal* — note it
# is NOT a veto on inclusion (see `CommitmentFrame.is_checkable`):
# "end inflation", "build the greatest economy in history", "unite our country" name a desired
# world-state with no instrument attached. They are real promises but they are not checkable
# against an action record — only against statistics, which is the separate claim-check surface
# (E8). Frames with this instrument should score LOW on `specificity` and will mostly fall below
# the floor. That is the intended behaviour, not a gap: silently inventing an instrument for
# them is how a ledger starts asserting things it cannot support.
OUTCOME_ONLY = {Instrument.ACHIEVE_OUTCOME}


class CommitmentFrame(BaseModel):
    """A normalized "do X to Y by Z", extracted from a promise OR an action."""

    domain: Domain
    instrument: Instrument
    object: str = Field(description="What the action operates on, in policy vocabulary "
                                    "rather than campaign phrasing")

    target_metric: str | None = None     # "gas prices", "border crossings"
    direction: str | None = None         # up | down | eliminate | create
    magnitude: str | None = None         # "under $2", "largest in history"

    deadline: str | None = None          # "day one", "first 100 days", ISO date

    # 0 = pure aspiration ("we're going to look at that"), 1 = flat commitment ("I will sign").
    hedge: float = Field(ge=0.0, le=1.0, default=0.0)
    # 0 = unfalsifiable, 1 = fully checkable against a specific act.
    specificity: float = Field(ge=0.0, le=1.0, default=0.5)

    def is_checkable(self, floor: float = 0.4) -> bool:
        """Whether this promise can be adjudicated against an action record at all.

        The floor is what keeps "UNITE OUR COUNTRY BY BRINGING IT TO NEW AND RECORD LEVELS OF
        SUCCESS" off a ledger claiming to show kept vs. broken. Dropping it is not a coverage
        failure — scoring it would be a correctness failure.

        Deliberately keyed on `specificity` ALONE. An earlier version also vetoed anything with
        instrument `achieve_outcome`, which double-counted the same judgment and then fought
        it: the framing model labelled "Seal the Border, and Stop the Migrant Invasion" an
        outcome while scoring it 0.80 checkable — and it IS checkable, there are border
        enforcement orders to point at. `specificity` now asks precisely the right question
        ("could a specific government act confirm or refute this?"), so a second gate on
        instrument only overrode a better-informed answer with a coarser one.
        """
        return self.specificity >= floor


class FramedStatement(BaseModel):
    """A promise seed plus its frame, carrying the receipt through."""

    statement_id: str
    frame: CommitmentFrame | None        # None when the LLM judged it not a commitment
    quote: str | None = None             # verbatim supporting line, for the card
    reject_reason: str | None = None

    # The distinct commitments bundled into this promise. `frame` describes only the largest
    # of them and exists to find candidate actions; THIS is what actually gets judged. A
    # promise is not kept because its easiest part was.
    components: list[str] = []


class FramedAction(BaseModel):
    action_id: str
    frame: CommitmentFrame | None
    reject_reason: str | None = None
