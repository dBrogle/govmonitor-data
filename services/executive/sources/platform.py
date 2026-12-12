"""The 2024 Republican Party Platform → Trump's own "20 Promises to the American People".

This is the ledger's spine and it needs NO LLM: the twenty promises are set as their own
all-caps block elements, so a deterministic parser recovers them exactly. That matters beyond
cost — the row titles end up being *his campaign's own words, ranked by his own campaign*,
which structurally removes the "you put words in his mouth" objection that any LLM-synthesized
promise text would invite.

The platform is also hosted as clean full text by the American Presidency Project, so unlike
Agenda47 it needs no Wayback archaeology — one fetch.
"""

import re
from datetime import datetime, timezone

from ..models import Statement
from .http import PoliteSession, to_lines

APP_URL = "https://www.presidency.ucsb.edu/documents/2024-republican-party-platform"

# The platform was adopted at the RNC on this date; the page itself doesn't expose a clean
# machine-readable date, and every plank shares it.
ADOPTED = "2024-07-08"

# The promise list runs from this plank to the twentieth. Anchoring on the first plank's text
# is more robust than anchoring on a heading, which the APP transcription renders
# inconsistently.
_FIRST_PLANK = "SEAL THE BORDER"
_EXPECTED = 20

# A plank is a long, essentially all-caps line. The chapter headings that follow the promise
# list look similar but are numbered ("1. DEFEAT INFLATION..."), so they're excluded.
_NUMBERED = re.compile(r"^\d+\.")
_MIN_LEN = 20
_CAPS_RATIO = 0.85


def _is_plank(line: str) -> bool:
    letters = [c for c in line if c.isalpha()]
    if len(line) < _MIN_LEN or not letters or _NUMBERED.match(line):
        return False
    return sum(c.isupper() for c in letters) / len(letters) > _CAPS_RATIO


def fetch_platform_promises(session: PoliteSession | None = None) -> list[Statement]:
    """The 20 platform promises as `promise_seed` statements.

    Raises if the parse doesn't recover exactly 20. This is deliberate: a silent partial parse
    would quietly shrink the ledger's spine, and a wrong-but-plausible corpus is far worse than
    a loud failure (the s6 lesson — an unreachable site and an empty one must never look alike).
    """
    session = session or PoliteSession()
    lines = to_lines(session.get_text(APP_URL))

    try:
        start = next(i for i, l in enumerate(lines) if l.startswith(_FIRST_PLANK))
    except StopIteration:
        raise RuntimeError(
            f"platform parse failed: anchor {_FIRST_PLANK!r} not found at {APP_URL} — "
            "the APP transcription has changed shape"
        )

    planks: list[str] = []
    for line in lines[start:]:
        if _is_plank(line):
            planks.append(line)
        if len(planks) == _EXPECTED:
            break

    if len(planks) != _EXPECTED:
        raise RuntimeError(
            f"platform parse failed: recovered {len(planks)} planks, expected {_EXPECTED}"
        )

    now = datetime.now(timezone.utc).isoformat()
    return [
        Statement(
            id=f"platform-{i:02d}",
            source="platform",
            kind="promise_seed",
            title=_titlecase(p),
            date=ADOPTED,
            text=p,
            url=APP_URL,
            fetched_at=now,
        )
        for i, p in enumerate(planks, 1)
    ]


# Minor words stay lowercase unless they lead the title.
_MINOR = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "including", "into",
          "of", "on", "or", "the", "to", "with"}
# Tokens that are genuinely acronyms/initialisms and must survive as-is.
_KEEP = {"U.S.", "US", "DC", "K-12", "WWIII"}


def _titlecase(plank: str) -> str:
    """All-caps planks are shouty; title case reads better on a card without changing wording."""
    words = plank.rstrip(".").strip().split()
    out = []
    for i, w in enumerate(words):
        # Strip trailing punctuation but NOT periods: acronyms like "U.S." contain them.
        bare = w.strip(",!?;:")
        trail = w[len(bare):]
        if bare in _KEEP:
            out.append(bare + trail)
        elif bare.lower() in _MINOR and i > 0:
            out.append(w.lower())
        elif w.isupper() or bare.isupper():
            # Capitalize each hyphenated part so PRO-HAMAS -> Pro-Hamas, not Pro-hamas.
            out.append("-".join(part.capitalize() for part in bare.split("-")) + trail)
        else:
            out.append(w)
    return " ".join(out)
