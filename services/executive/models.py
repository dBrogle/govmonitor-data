"""Core types for the promise ledger. Jurisdiction-agnostic by design.

A `Statement` is something the executive said *before* taking office; an `Action` is something
they did *after*. Everything downstream (framing, corroboration, linking, adjudication) sees
only these two types plus `CommitmentFrame`, which is what lets a governor drop in behind the
same pipeline as a president.
"""

from pydantic import BaseModel


class Statement(BaseModel):
    """One piece of pre-election source material.

    Two flavours, distinguished by `kind`:
      - `promise_seed` — a pre-written, formally-stated commitment (a platform plank, an
        Agenda47 page). These SEED the ledger.
      - `speech` — a rally/debate/interview transcript. These only ever CORROBORATE seeds and
        supply verbatim spoken receipts; they never introduce a ledger row of their own.
    """

    id: str
    source: str          # "platform" | "agenda47" | "app_speech"
    kind: str            # "promise_seed" | "speech"
    title: str
    date: str | None     # ISO-8601; None when the source doesn't state one
    text: str
    url: str             # citable public URL — this is the receipt, never drop it
    fetched_at: str

    # The executive's own FIRST-PERSON words, when the source distinguishes them from
    # third-party description. Agenda47 pages carry a campaign-written summary ("President
    # Trump announced his plan to...") followed by a TRANSCRIPT of him speaking ("When I am
    # back in the White House, I will..."). Only the latter is a quote we can put on a card
    # and attribute to him, so it is worth keeping separable rather than flattening both into
    # `text`. None when the source draws no such distinction.
    verbatim_text: str | None = None


class Action(BaseModel):
    """One act taken in office, normalized across very different instruments."""

    id: str
    source: str          # "federal_register" | "congress_gov"
    instrument: str      # executive_order | proclamation | memorandum | signed_law | veto | ...
    title: str
    date: str | None     # signing/action date, ISO-8601
    text: str
    url: str
    identifier: str | None = None   # e.g. "EO 14156", "Public Law 119-21"
    # Where the full legal text lives. Deliberately NOT fetched in bulk (see
    # `federal_register.fetch_actions`) — E7 pulls it on demand for shortlisted candidates.
    text_url: str | None = None


class Executive(BaseModel):
    """Who we are building a ledger for.

    Adding a governor — or Trump's 2016 cycle — is a new descriptor plus an adapter, with no
    change to any pipeline stage.
    """

    slug: str            # "trump-2024"
    name: str
    jurisdiction: str    # "US"
    election_date: str   # promises must predate this
    term_start: str      # actions must fall on/after this
    term_end: str | None = None
    adapter: str = "federal"
    adapter_config: dict = {}
