"""Legislation the executive signed into law, from Congress.gov.

Not every promise is kept by executive order. "No tax on tips" and "large tax cuts for
workers" were delivered — if at all — through legislation, so a ledger built only on the
Federal Register would score them `no_action_found` and be wrong.

DELIBERATE DUPLICATION: this is a small, focused Congress.gov client rather than a reuse of
`services/congress/congress.py`. The isolation rule for this package is a hard requirement,
and the two clients want different things — that one is member-centric and caches per-member,
this one only ever asks "what became law during this term". The duplicated surface is ~30
lines of HTTP; coupling the executive ledger to the congressional pipeline's caching model
would cost far more than that.

KNOWN GAP: vetoes — measured, and smaller than it looks. Congress.gov exposes no veto
endpoint (a veto shows up only as an action of type `Veto` inside an individual bill's action
list, which would mean walking every bill of the congress), so vetoes are not collected.

Before building around that gap we measured it. govinfo's CPD collection does index veto
messages, and a search for "Returning Without Approval" since 2025-01-20 returns exactly TWO:
the Miccosukee Reserved Area Amendments Act and the Finish the Arkansas Valley Conduit Act.
Both are local land-and-water bills; neither touches any promise in the ledger.

So collecting vetoes would add two rows that link to nothing. It is not the reason the ledger
surfaces no contradictions — see the note on corpus asymmetry in `adjudicate.py`. Worth
revisiting only if the veto count grows, and the query above is how to check.
"""

import os
import re
from datetime import date
from itertools import cycle

from ..models import Action
from .http import PoliteSession

BASE = "https://api.congress.gov/v3"
PER_PAGE = 250

# How much CRS summary to keep per law.
#
# Sized for the LINKER, not the framing prompt. An omnibus bill does dozens of things, and the
# provisions that fulfil a specific promise sit deep inside: PL 119-21's summary runs 168,000
# characters, and its tips/overtime provisions — which a headline promise turns on — sit at
# character 78,266. Both a 4,000 and a 40,000 char window hid them. There is no safe truncation
# point, because there is no reason the provision fulfilling a given promise should appear
# early, so we store summaries WHOLE.
#
# The cost is only disk: E5's framing prompt still reads just the first 4,000 characters (a
# gist is all it needs to classify the act), and E6's containment scoring is pure string work.
# There are ~105 laws per congress, so this is megabytes, not gigabytes.
SUMMARY_CHARS = 250_000

_TAG = re.compile(r"<[^>]+>")


def _keys() -> list[str]:
    """api.data.gov keys from the environment, round-robined (rate limits are per key)."""
    keys, i = [], 1
    while (k := os.getenv(f"CONGRESS_API_KEY_{i}")) and k != "put_key_here":
        keys.append(k)
        i += 1
    if not keys and (single := os.getenv("CONGRESS_API_KEY")):
        keys.append(single)
    return keys or ["DEMO_KEY"]


def _summary(session: PoliteSession, keyring, congress: int, bill_type: str,
             number: str) -> str:
    """The CRS summary of a bill — what the act actually DOES.

    Without this the linker is blind to legislation, because law TITLES carry almost no
    content: the July 2025 tax act is titled "An act to provide for reconciliation pursuant to
    title II of H. Con. Res. 14". Lexically that matches nothing, so "no tax on tips" — a
    headline promise delivered by that bill — would have scored `no_action_found` and silently
    denied him credit he was owed. The CRS summary for it names tips and overtime explicitly.
    """
    try:
        r = session.get(f"{BASE}/bill/{congress}/{bill_type}/{number}/summaries",
                        params={"api_key": next(keyring), "format": "json"})
        r.raise_for_status()
        summaries = r.json().get("summaries") or []
    except Exception:
        return ""
    if not summaries:
        return ""
    # Last entry is the most recent revision — i.e. the enacted text, not an early draft.
    text = _TAG.sub(" ", summaries[-1].get("text") or "")
    return " ".join(text.split())[:SUMMARY_CHARS]


def fetch_laws(session: PoliteSession | None = None, *, congress: int, since: date,
               with_summaries: bool = True) -> tuple[list[Action], list[str]]:
    """Public laws enacted in `congress` on or after `since`.

    Returns (actions, failures). The date filter is applied client-side: the endpoint has no
    date parameter, and a congress spans the term boundary we care about.
    """
    session = session or PoliteSession(crawl_delay=0.2)
    keyring = cycle(_keys())

    actions: list[Action] = []
    failed: list[str] = []
    offset = 0
    while True:
        params = {"limit": PER_PAGE, "offset": offset, "format": "json",
                  "api_key": next(keyring)}
        r = session.get(f"{BASE}/law/{congress}", params=params)
        r.raise_for_status()
        bills = r.json().get("bills") or []
        if not bills:
            break

        for b in bills:
            enacted = (b.get("latestAction") or {}).get("actionDate")
            if not enacted or enacted < since.isoformat():
                continue
            law = (b.get("laws") or [{}])[0]
            num, typ = b.get("number"), (b.get("type") or "").lower()
            summary = _summary(session, keyring, congress, typ, num) if with_summaries else ""
            if with_summaries and not summary:
                failed.append(f"{typ}{num} (no summary)")
            actions.append(Action(
                id=f"law-{congress}-{typ}{num}",
                source="congress_gov",
                instrument="signed_law",
                title=b.get("title") or "",
                date=enacted,
                text=summary,   # CRS summary: the only content-bearing text a law has
                url=f"https://www.congress.gov/bill/{congress}th-congress/"
                    f"{'house-bill' if typ == 'hr' else 'senate-bill'}/{num}",
                identifier=law.get("number") and f"Public Law {law['number']}",
            ))

        if len(bills) < PER_PAGE:
            break
        offset += PER_PAGE

    return actions, failed
