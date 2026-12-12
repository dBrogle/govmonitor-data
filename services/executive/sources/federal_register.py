"""Presidential actions from the Federal Register — the primary "do" side.

Every executive order, proclamation, memorandum, notice and determination, with full legal
text and a signing date. No API key, generous limits.

Retrieval note that shaped the whole design: FR's full-text index is strong when you query it
in *policy* vocabulary and useless when you query it in *campaign* vocabulary. Measured —
"national energy emergency" returns the matching EO at rank 1; "drill baby drill" returns
nothing useful, for the same act. That is why E6 never searches with a promise's own words and
E5 frames actions into the same `CommitmentFrame` vocabulary the promises are framed into.
"""

from datetime import date
from typing import Iterable

from ..models import Action
from .http import PoliteSession

API = "https://www.federalregister.gov/api/v1/documents.json"

# NOTE: the memorandum slug is `memorandum`. `presidential_memorandum` is rejected by the API
# with {"presidential_document_type": "invalid value"} — an easy and silent-looking mistake,
# since an invalid filter yields a null count rather than an error the caller notices.
DOC_TYPES = ["executive_order", "proclamation", "memorandum", "notice", "determination"]

# `presidential_document_type` is FILTERABLE but not RETURNABLE — asking for it in fields[]
# fails the whole request with "field not valid". We query one type at a time anyway, so the
# type is tagged onto each result from the loop variable instead.
FIELDS = ["document_number", "title", "signing_date", "publication_date",
          "executive_order_number", "html_url", "raw_text_url", "citation"]

PER_PAGE = 100


def _params(doc_type: str, president: str, since: date, page: int) -> list[tuple[str, str]]:
    p = [
        ("per_page", str(PER_PAGE)),
        ("page", str(page)),
        ("order", "oldest"),
        ("conditions[type][]", "PRESDOCU"),
        ("conditions[presidential_document_type][]", doc_type),
        ("conditions[president][]", president),
        ("conditions[publication_date][gte]", since.isoformat()),
    ]
    return p + [("fields[]", f) for f in FIELDS]


def list_actions(session: PoliteSession, *, president: str, since: date,
                 doc_types: list[str] | None = None) -> list[dict]:
    """Action metadata (no full text yet — that is one fetch per document)."""
    out: list[dict] = []
    for doc_type in (doc_types or DOC_TYPES):
        page = 1
        while True:
            r = session.get(API, params=_params(doc_type, president, since, page))
            if r.status_code == 400:
                raise RuntimeError(
                    f"Federal Register rejected presidential_document_type={doc_type!r}: "
                    f"{r.text[:200]}"
                )
            r.raise_for_status()
            data = r.json()
            results = data.get("results") or []
            for r_ in results:
                r_["presidential_document_type"] = doc_type
            out.extend(results)
            # FR caps pagination at 2,000 results; we stay far below that per type.
            if len(results) < PER_PAGE or not data.get("next_page_url"):
                break
            page += 1
    return out


def fetch_actions(session: PoliteSession | None = None, *, president: str, since: date,
                  with_text: bool = False) -> tuple[list[Action], list[str]]:
    """Action METADATA. Returns (actions, failed_document_numbers).

    `with_text` defaults to **False**, and that is a deliberate architectural choice, not a
    shortcut:

    1. federalregister.gov BLOCKS bulk full-text scraping. Fetching all 588 documents got this
       IP redirected to `unblock.federalregister.gov`, and the block page is served as HTTP 200
       — so a naive run fills the corpus with 588 identical "Request Access" pages and passes
       a 0%-failure check. (`PoliteSession.get_text` now detects this by content.) The JSON API
       is a separate, permissive endpoint and stays fine.
    2. We do not need it in bulk. FR titles are unusually descriptive — "Declaring a National
       Energy Emergency", "Ending the Weaponization of the Federal Government" — and carry
       enough for E5 to frame domain/instrument/object. (The API's `abstract` field is null for
       presidential documents, so the title is what there is.)
    3. Full text matters only at ADJUDICATION, for the handful of actions actually shortlisted
       against a promise — roughly 30 promises x k candidates, a few hundred documents at most.
       `fetch_text` gets those on demand, politely and cached.

    Framing 588 x ~10k chars would also have cost more in tokens than the entire rest of the
    pipeline, to describe boilerplate.
    """
    session = session or PoliteSession(crawl_delay=0.2)
    meta = list_actions(session, president=president, since=since)

    actions: list[Action] = []
    failed: list[str] = []
    for m in meta:
        num = m.get("document_number") or ""
        text = ""
        if with_text and m.get("raw_text_url"):
            try:
                text = session.get_text(m["raw_text_url"], timeout=45)
            except Exception:
                failed.append(num)
                continue
        eo = m.get("executive_order_number")
        raw_url = m.get("raw_text_url")
        actions.append(Action(
            id=f"fr-{num}",
            source="federal_register",
            instrument=m.get("presidential_document_type") or "unknown",
            title=m.get("title") or "",
            date=m.get("signing_date") or m.get("publication_date"),
            text=text,
            url=m.get("html_url") or "",
            identifier=f"EO {eo}" if eo else None,
            text_url=raw_url,
        ))
    return actions, failed


def fetch_text(session: PoliteSession, raw_text_url: str) -> str:
    """Full legal text for ONE document, for adjudication.

    Call this only for shortlisted candidates and keep the session's crawl delay high — this
    is the endpoint that blocks. Raises `BlockedError` rather than returning a wall.
    """
    return session.get_text(raw_text_url, timeout=45)


def iter_instruments() -> Iterable[str]:
    return iter(DOC_TYPES)
