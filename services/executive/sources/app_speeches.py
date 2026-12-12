"""Campaign speeches, debates and interviews from the American Presidency Project.

These are NOT promise seeds. They only ever corroborate the formally-stated promises from the
platform and Agenda47, and supply verbatim spoken receipts — a rally quote is what makes a
ledger row feel like evidence rather than an assertion.

Coverage is knowingly thin: APP has transcribed **31** Trump documents for the 2023–2024 cycle
versus **868** for 2015–2016 (verified with the identical query shape, so this is real sparsity,
not a bad filter). That is acceptable precisely because speeches don't define the ledger — they
decorate it. If APP backfills the cycle later, this adapter picks the new documents up for free.

APP publishes `Crawl-delay: 10` and hand-maintains a bot block list. We honour the delay and
never parallelize: 31 documents is ~5 minutes, which is a fine price for not being blocked.
"""

import re
from datetime import datetime, timezone

from ..models import Statement
from .http import PoliteSession, to_lines

BASE = "https://www.presidency.ucsb.edu"
SEARCH = BASE + "/advanced-search?from%5Bdate%5D={start}&to%5Bdate%5D={end}&person2={person}"

# APP's internal person id. Trump = 200301 (from the site's own filter URLs).
TRUMP_PERSON_ID = "200301"

CRAWL_DELAY = 10.0

# Non-document links that appear in the results listing chrome.
_SKIP = ("archive-guidebook", "category-attributes", "app-categories", "presidents")
_DOC = re.compile(r'href="(/documents/[^"?#]+)"')
_DATE = re.compile(r"^([A-Z][a-z]+ \d{1,2}, \d{4})$")

# Documents that are about him rather than by him (court filings, third-party statements).
_NOT_SPEECH = re.compile(r"^(complaint|indictment|opinion|order|letter to)", re.I)


def _search_page(session: PoliteSession, start: str, end: str, person: str, page: int) -> list[str]:
    url = SEARCH.format(start=start, end=end, person=person) + f"&page={page}"
    html = session.get_text(url)
    return [p for p in dict.fromkeys(_DOC.findall(html))
            if not any(k in p for k in _SKIP)]


def list_documents(session: PoliteSession, start: str, end: str,
                   person: str = TRUMP_PERSON_ID, max_pages: int = 40) -> list[str]:
    """Every APP document path for this person in the window. Dates are MM-DD-YYYY."""
    seen: list[str] = []
    known: set[str] = set()
    for page in range(max_pages):
        paths = _search_page(session, start, end, person, page)
        fresh = [p for p in paths if p not in known]
        if not fresh:
            break            # the pager repeats the last page rather than 404ing
        known.update(fresh)
        seen.extend(fresh)
    return seen


def _parse_document(lines: list[str]) -> tuple[str, str | None, str] | None:
    """(title, iso_date, transcript) — APP pages put the title first, then a date line."""
    # Chrome runs until the document title, which is the first line that isn't a nav label
    # and is followed somewhere by a date line.
    date, date_idx = None, None
    for i, line in enumerate(lines[:400]):
        m = _DATE.match(line.strip())
        if m:
            try:
                date = datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
                date_idx = i
                break
            except ValueError:
                continue
    if date_idx is None:
        return None

    # The title is the last substantial line before the date.
    title = next((l.strip() for l in reversed(lines[:date_idx])
                  if len(l.strip()) > 15 and not l.strip().endswith(")")), None)
    if not title:
        return None

    body = "\n".join(l.strip() for l in lines[date_idx + 1:] if len(l.strip()) > 2).strip()
    return title, date, body


def fetch_speeches(session: PoliteSession | None = None, *, start: str, end: str,
                   person: str = TRUMP_PERSON_ID, limit: int | None = None
                   ) -> tuple[list[Statement], list[str]]:
    """Returns (statements, failed_paths). Failures are RETURNED, never swallowed."""
    session = session or PoliteSession(crawl_delay=CRAWL_DELAY)
    paths = list_documents(session, start, end, person)
    if limit:
        paths = paths[:limit]

    now = datetime.now(timezone.utc).isoformat()
    out: list[Statement] = []
    failed: list[str] = []

    for path in paths:
        slug = path.rsplit("/", 1)[-1]
        if _NOT_SPEECH.match(slug):
            continue            # court filings etc. are about him, not said by him
        try:
            parsed = _parse_document(to_lines(session.get_text(BASE + path)))
        except Exception:
            failed.append(path)
            continue
        if not parsed:
            failed.append(path)
            continue
        title, date, body = parsed
        out.append(Statement(
            id=f"app-{slug}",
            source="app_speech",
            kind="speech",
            title=title,
            date=date,
            text=body,
            url=BASE + path,
            fetched_at=now,
            verbatim_text=body,   # an APP transcript is entirely his own spoken words
        ))
    return out, failed
