"""Agenda47 — the campaign's own policy-promise pages, recovered from the Wayback Machine.

Agenda47 was a set of ~68 pages, one policy promise each, published on donaldjtrump.com during
the 2024 campaign. The live site now 404s them, so the only route is archive.org.

Two things make this fiddly, and both are handled by trying multiple snapshots per page:
  1. Some snapshots return 403.
  2. Some captured the Cloudflare "Just a moment..." interstitial instead of the page, which
     returns HTTP 200 — a success code carrying no content. That is exactly the failure mode
     that nearly shipped an empty stances dataset in s6, so we detect it explicitly rather
     than trusting the status code.

We prefer EARLIER snapshots: the page as it stood when the promise was made is the honest
receipt, and later captures are more likely to be post-election re-renders or error pages.
"""

import json
import re
import urllib.parse
from datetime import datetime, timezone

from ..models import Statement
from .http import PoliteSession, to_lines

CDX = ("http://web.archive.org/cdx/search/cdx?url=donaldjtrump.com/agenda47*"
       "&output=json&filter=statuscode:200&collapse=digest&fl=original,timestamp")

_SLUG = re.compile(r"/agenda47/([a-z0-9\-]+)/?$")
# Wayback replay adds its own banner/toolbar; `id_` asks for the raw capture instead.
_REPLAY = "https://web.archive.org/web/{ts}/{url}"

# Signatures of a capture that returned a wall instead of the page.
_BLOCKED = re.compile(r"just a moment|enable javascript and cookies|attention required", re.I)
_MIN_CHARS = 400          # a real promise page is a few thousand chars
_MAX_SNAPSHOTS = 4        # per slug, before giving up


def list_snapshots(session: PoliteSession) -> dict[str, list[str]]:
    """slug -> capture timestamps, oldest first."""
    rows = json.loads(session.get_text(CDX, timeout=90))[1:]
    out: dict[str, list[str]] = {}
    for original, ts in rows:
        m = _SLUG.search(urllib.parse.urlparse(original).path)
        if not m or m.group(1) == "agenda47":
            continue
        out.setdefault(m.group(1), []).append(ts)
    for slug in out:
        out[slug] = sorted(set(out[slug]))
    return out


def _extract(lines: list[str]) -> tuple[tuple[str, str | None, str, str | None] | None, str | None]:
    """((title, iso_date, body, verbatim), None) on success, or (None, reason) on a skip.

    The reason matters: a Cloudflare wall or a dropped fetch means we FAILED to read a page
    that exists, while a video-only post genuinely has no text to read. Only the former should
    count against the run's failure threshold — conflating them would either mask real
    throttling or fail good runs because the campaign posted videos.

    Page shape is stable across captures, but the heading is NOT always prefixed "Agenda47:" —
    policy pages appear in two flavours:

        Agenda47: Addressing Rise of Chronic Childhood Illnesses          (video posts)
        President Trump Will Build a New Missile Defense Shield            (written policy)

    Anchoring on the "Agenda47:" prefix silently dropped half the corpus, including the Iron
    Dome pledge. The reliable anchor is the <title> element, which always ends
    "| Agenda47 | Donald J. Trump"; the on-page heading is the line that repeats its first
    segment.

        <title>                     <- title | Agenda47 | Donald J. Trump
        ...nav chrome...
        <heading>                   <- same text, no suffix
        February 02, 2023           <- date
        Facebook / Twitter
        <body>
        TRANSCRIPT                  <- present only on video posts
        <his own first-person words>
        Follow Us                   <- footer
    """
    if not lines:
        return None, "empty response"
    joined = "\n".join(lines)
    if _BLOCKED.search(joined[:2000]):
        return None, "blocked (interstitial captured)"
    if len(joined) < _MIN_CHARS:
        return None, "no text content"

    # The <title> is the first line and carries the site suffix; strip it to get the title.
    if _SITE_SUFFIX not in lines[0]:
        return None, "not an agenda47 page"
    title = lines[0].split(" | ")[0].strip()
    if title.lower().startswith("agenda47:"):
        title = title.split(":", 1)[1].strip()
    if not title:
        return None, "no title"

    # Locate the on-page heading: the last line matching the title (with or without prefix).
    wanted = {title.lower(), f"agenda47: {title}".lower()}
    heads = [i for i, l in enumerate(lines) if l.strip().lower() in wanted]
    if not heads:
        return None, "heading not found"
    hi = heads[-1]

    date, body_start = None, hi + 1
    m = _DATE.match(lines[hi + 1].strip()) if hi + 1 < len(lines) else None
    if m:
        try:
            date = datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
            body_start = hi + 2
        except ValueError:
            pass

    body_lines = []
    for line in lines[body_start:]:
        if _FOOTER.match(line.strip()):
            break
        if not _is_chrome(line):
            body_lines.append(line.strip())

    # Split the campaign's third-person summary from his verbatim remarks. Written policy
    # pages have no TRANSCRIPT section at all, so verbatim is legitimately None for those.
    verbatim = None
    if "TRANSCRIPT" in body_lines:
        t = body_lines.index("TRANSCRIPT")
        verbatim = "\n".join(body_lines[t + 1:]).strip() or None

    if not body_lines:
        # Video-only post: heading, date, social links, footer — and no prose. Nothing to
        # frame a commitment from, but not a scraping failure either.
        return None, "no body text"
    return (title, date, "\n".join(body_lines).strip(), verbatim), None


_SITE_SUFFIX = "| Agenda47 |"

_DATE = re.compile(r"^([A-Z][a-z]+ \d{1,2}, \d{4})$")
_FOOTER = re.compile(r"^(follow us|paid for by|privacy policy|terms of service|© ?\d{4})", re.I)
_CHROME = re.compile(
    r"^(contribute|shop|platform|news|events|get involved|trump force 47|protect the vote|"
    r"back to videos|facebook|twitter|truth|donate|menu|skip to main content|text|trump|to|"
    r"\d{5}|join president trump|rsvp|the wayback machine|collected by|timestamps|"
    r"about this capture|\d+ captures)$",
    re.I,
)


def _is_chrome(line: str) -> bool:
    t = line.strip()
    return len(t) < 3 or bool(_CHROME.match(t)) or t.upper().startswith("JOIN PRESIDENT TRUMP")


# Skip reasons that mean "we failed to read a page that exists" rather than "this page has
# nothing to read". Only these count against the run's failure threshold.
FETCH_FAILURES = {"unreachable", "blocked (interstitial captured)", "empty response"}


def fetch_agenda47(session: PoliteSession | None = None, limit: int | None = None
                   ) -> tuple[list[Statement], dict[str, str]]:
    """Returns (statements, {slug: skip_reason}). Skips are RETURNED, never swallowed."""
    session = session or PoliteSession(crawl_delay=1.0)
    snaps = list_snapshots(session)
    slugs = sorted(snaps)[:limit] if limit else sorted(snaps)

    now = datetime.now(timezone.utc).isoformat()
    out: list[Statement] = []
    skipped: dict[str, str] = {}

    for slug in slugs:
        got, reason = None, "unreachable"
        for ts in snaps[slug][:_MAX_SNAPSHOTS]:
            url = f"https://www.donaldjtrump.com/agenda47/{slug}"
            try:
                html = session.get_text(_REPLAY.format(ts=ts, url=url), timeout=60)
            except Exception:
                continue
            got, reason = _extract(to_lines(html))
            if got:
                title, date, body, verbatim = got
                out.append(Statement(
                    # Slugs already begin with "agenda47-"; don't double the prefix.
                    id=slug if slug.startswith("agenda47-") else f"agenda47-{slug}",
                    source="agenda47",
                    kind="promise_seed",
                    title=title,
                    date=date,
                    text=body,
                    url=_REPLAY.format(ts=ts, url=url),   # the archived capture IS the receipt
                    fetched_at=now,
                    verbatim_text=verbatim,
                ))
                break
        if not got:
            skipped[slug] = reason or "unknown"

    return out, skipped
