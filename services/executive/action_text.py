"""Disk cache for full action text, fetched on demand at adjudication time.

Adjudication needs the actual text of the handful of acts shortlisted against each promise —
but federalregister.gov blocks bulk scraping, so E2 collects metadata only and E7 pulls the
few hundred it needs at a 3-second crawl delay. That is ~12 minutes, and without a cache it is
12 minutes EVERY run, including runs where only the adjudication prompt changed.

That cost shapes behaviour, which is the real argument for fixing it: a stage that takes twelve
minutes to re-run is a stage you tune less often than you should, and the adjudication prompt
is the one most worth tuning. It mirrors the `s6_corpus` cache for exactly the same reason.

Cached by document id, so it survives re-runs of every other stage.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

CACHE_DIR = Path(__file__).parent.parent.parent / "pipeline" / "output" / "e7_action_text"


def _path(action_id: str) -> Path:
    # Document ids contain slashes in some sources; keep them filesystem-safe.
    return CACHE_DIR / f"{action_id.replace('/', '_')}.json"


def get(action_id: str) -> str | None:
    f = _path(action_id)
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text())["text"]
    except (ValueError, OSError, KeyError):
        return None


def put(action_id: str, text: str) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _path(action_id).write_text(json.dumps({
        "action_id": action_id,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "text": text,
    }))


def put_miss(action_id: str) -> None:
    """Record that a document could not be fetched.

    Cached as an empty string so a blocked or missing document is not re-attempted on every
    run — the 3-second crawl delay makes retrying known failures the slowest thing the stage
    does, and the guardrails already treat missing text as "we don't know", never as evidence.
    """
    put(action_id, "")
