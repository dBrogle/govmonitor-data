"""E1 campaign-corpus parsing tests — offline, no network.

The parsers are the fragile part of E1: they read HTML from three upstreams we don't control,
and a silent parse regression would quietly shrink or corrupt the ledger's spine. These tests
pin the shapes we actually observed on real pages.
"""

import pytest

from services.executive.sources import agenda47, platform
from services.executive.sources.http import to_lines


# ── HTML → lines ──────────────────────────────────────────────────────────────

def test_block_tags_become_line_breaks():
    """The platform's planks are distinguished ONLY by being their own element, so flattening
    block tags to spaces (as the congressional scraper does) would destroy the structure the
    deterministic parser depends on."""
    lines = to_lines("<div>SEAL THE BORDER</div><div>END INFLATION</div>")
    assert lines == ["SEAL THE BORDER", "END INFLATION"]


def test_entities_are_unescaped():
    assert to_lines("<p>Women&#39;s Sports &amp; more</p>") == ["Women's Sports & more"]


def test_script_and_nav_are_stripped():
    html = "<nav>Menu</nav><script>var x=1;</script><p>Real text</p>"
    assert to_lines(html) == ["Real text"]


# ── platform ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("line,expected", [
    ("SEAL THE BORDER, AND STOP THE MIGRANT INVASION", True),
    ("KEEP MEN OUT OF WOMEN'S SPORTS", True),
    # Chapter headings follow the promise list and look similar, but are numbered.
    ("1. DEFEAT INFLATION, AND QUICKLY BRING DOWN ALL PRICES.", False),
    ("Short", False),
    ("This is ordinary sentence case and not a plank at all", False),
])
def test_plank_detection(line, expected):
    assert platform._is_plank(line) is expected


@pytest.mark.parametrize("plank,expected", [
    ("SEAL THE BORDER, AND STOP THE MIGRANT INVASION",
     "Seal the Border, and Stop the Migrant Invasion"),
    # Acronyms must survive: periods are not stripped before the keep-list check.
    ("KEEP THE U.S. DOLLAR AS THE WORLD'S RESERVE CURRENCY",
     "Keep the U.S. Dollar as the World's Reserve Currency"),
    # Trailing punctuation must not hide an acronym from the keep-list.
    ("REBUILD OUR CITIES, INCLUDING WASHINGTON DC, MAKING THEM SAFE",
     "Rebuild Our Cities, including Washington DC, Making Them Safe"),
    # Hyphenated proper nouns capitalize each part.
    ("DEPORT PRO-HAMAS RADICALS", "Deport Pro-Hamas Radicals"),
])
def test_titlecase(plank, expected):
    assert platform._titlecase(plank) == expected


# ── agenda47 ──────────────────────────────────────────────────────────────────

REAL_PAGE = [
    "Agenda47: Addressing Rise of Chronic Childhood Illnesses | Agenda47 | Donald J. Trump",
    "TEXT", "TRUMP", "TO", "88022", "Skip to main content", "Back to Videos",
    "Agenda47: Addressing Rise of Chronic Childhood Illnesses",
    "June 06, 2023",
    "Facebook", "Twitter",
    "Mar-a-Lago, FL—",
    "In a new Agenda47 video, President Donald J. Trump announced his plan.",
    "TRANSCRIPT",
    "When I am back in the White House, I will establish a special Commission.",
    "Thank you.",
    "Follow Us",
    "Paid for by Never Surrender Inc.",
]


def test_extract_prefers_on_page_heading_over_title_tag():
    """The <title> element carries a ' | Agenda47 | Donald J. Trump' suffix that must not
    leak into a card title, so the LAST heading wins, not the first."""
    (title, date, body, verbatim), _ = agenda47._extract(REAL_PAGE)
    assert title == "Addressing Rise of Chronic Childhood Illnesses"


def test_extract_parses_date():
    (_, date, _, _), _ = agenda47._extract(REAL_PAGE)
    assert date == "2023-06-06"


def test_extract_separates_verbatim_from_campaign_summary():
    """Only the TRANSCRIPT half is his own first-person words — the half we can quote and
    attribute to him. The summary above it is written by the campaign about him."""
    (_, _, body, verbatim), _ = agenda47._extract(REAL_PAGE)
    assert "When I am back in the White House" in verbatim
    assert "President Donald J. Trump announced his plan" not in verbatim
    assert "President Donald J. Trump announced his plan" in body


def test_extract_drops_chrome_and_footer():
    (_, _, body, _), _ = agenda47._extract(REAL_PAGE)
    for junk in ("88022", "Skip to main content", "Back to Videos", "Facebook",
                 "Follow Us", "Paid for by"):
        assert junk not in body


def test_cloudflare_wall_is_rejected_despite_http_200():
    """A capture of the 'Just a moment...' interstitial returns 200 with no content. Trusting
    the status code would have accepted it as a real page — the exact failure mode that let s6
    ship 91% missing stated positions."""
    wall = ["Just a moment...", "Enable JavaScript and cookies to continue"] * 40
    got, reason = agenda47._extract(wall)
    assert got is None
    assert reason in agenda47.FETCH_FAILURES, "a wall is a FETCH failure, not an empty page"


def test_page_without_heading_is_rejected():
    assert agenda47._extract(["Some other page entirely. " * 40])[0] is None


def test_page_below_min_length_is_rejected():
    assert agenda47._extract(["Agenda47: Tiny", "June 06, 2023"])[0] is None


# ── agenda47: the second page format ──────────────────────────────────────────
#
# Regression. The first sample of pages all used an "Agenda47: <promise>" heading, so the
# extractor anchored on that prefix — and silently dropped every WRITTEN policy page, whose
# heading is a plain sentence. That was half the corpus, including the Iron Dome pledge that
# backs platform promise #8. The reliable anchor is the <title> suffix, not the prefix.

WRITTEN_POLICY_PAGE = [
    "President Trump Will Build a New Missile Defense Shield | Agenda47 | Donald J. Trump",
    "TEXT", "TRUMP", "TO", "88022", "Skip to main content", "Back to Videos",
    "President Trump Will Build a New Missile Defense Shield",
    "February 02, 2023",
    "Facebook", "Twitter",
    "We must be able to defend our homeland from the deadly menace of nuclear weapons.",
    "President Trump will work with Congress to build a next generation missile "
    "defense shield, just as Israel is protected by the Iron Dome.",
    "Follow Us",
]


def test_extract_handles_written_policy_page_without_agenda47_prefix():
    got, reason = agenda47._extract(WRITTEN_POLICY_PAGE)
    assert got is not None, f"written-policy pages must not be dropped (got: {reason})"
    title, date, body, verbatim = got
    assert title == "President Trump Will Build a New Missile Defense Shield"
    assert date == "2023-02-02"
    assert "Iron Dome" in body


def test_written_policy_page_has_no_verbatim_section():
    """Written pages carry no TRANSCRIPT, so there is no first-person quote to attribute.
    That must be None rather than silently falling back to the campaign's prose about him."""
    (_, _, _, verbatim), _ = agenda47._extract(WRITTEN_POLICY_PAGE)
    assert verbatim is None


def test_page_without_site_suffix_is_rejected():
    """A capture of some other site (or a redirect) has no '| Agenda47 |' title suffix."""
    assert agenda47._extract(["Some Other Site | Example", "x " * 300])[0] is None


def test_inline_tags_do_not_shred_sentences():
    """A receipt has to be a whole sentence; bolded phrases must not become their own lines."""
    lines = to_lines("<p>Build a <b>state-of-the-art</b> missile <a href='#'>shield</a>.</p>")
    assert lines == ["Build a state-of-the-art missile shield."]


def test_video_only_page_is_not_counted_as_a_fetch_failure():
    """A post with a heading, a date and no prose is a video the campaign published, not a page
    we failed to read. Counting it as a failure would either mask real archive.org throttling
    or fail good runs simply because the campaign posted videos."""
    video_only = [
        "GREG KELLY REPORTS - NEWSMAX | Agenda47 | Donald J. Trump",
        "TEXT TRUMP TO 88022", "Skip to main content", "Back to Videos",
        "GREG KELLY REPORTS - NEWSMAX", "November 22, 2022",
        "Facebook", "Twitter", "Follow Us",
    ]
    got, reason = agenda47._extract(video_only)
    assert got is None
    assert reason not in agenda47.FETCH_FAILURES


# ── block pages that masquerade as content ────────────────────────────────────
#
# Regression, and the most expensive class of bug on this project. A server that refuses you
# with HTTP 200 does not fail — it silently fills the corpus with identical wall pages that
# pass every status-code check. It happened twice: Wayback's Cloudflare interstitial, and
# federalregister.gov returning 588 copies of "Federal Register :: Request Access" through an
# integrity check that reported 0% failures.

import pytest
import requests

from services.executive.sources.http import BlockedError, PoliteSession


class _FakeResponse:
    def __init__(self, text, status=200, history=()):
        self.text, self.status_code, self.history = text, status, history

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.mark.parametrize("wall", [
    "<html><title>Federal Register :: Request Access</title></html>",
    "<html><body>Just a moment...</body></html>",
    "Attention Required! | Cloudflare",
    "Access Denied",
    "Please verify you are a robot",
])
def test_block_pages_raise_despite_http_200(monkeypatch, wall):
    session = PoliteSession(crawl_delay=0)
    monkeypatch.setattr(session, "_get_once", lambda *a, **k: _FakeResponse(wall))
    with pytest.raises(BlockedError):
        session.get_text("https://example.gov/doc.txt")


def test_real_content_passes_through(monkeypatch):
    body = "Executive Order 14156 - Declaring a National Energy Emergency. " * 20
    session = PoliteSession(crawl_delay=0)
    monkeypatch.setattr(session, "_get_once", lambda *a, **k: _FakeResponse(body))
    assert session.get_text("https://example.gov/doc.txt") == body


def test_redirect_to_unblock_portal_is_a_block(monkeypatch):
    """federalregister.gov 302s a blocked client to unblock.federalregister.gov; requests
    follows it and hands back a perfectly valid 200 for the wrong page."""
    class _Hop:
        headers = {"location": "https://unblock.federalregister.gov"}

    session = PoliteSession(crawl_delay=0, retries=1)
    monkeypatch.setattr(session, "_get_once",
                        lambda *a, **k: _FakeResponse("portal", history=(_Hop(),)))
    with pytest.raises(BlockedError):
        session.get("https://www.federalregister.gov/documents/full_text/text/x.txt")
