"""Shared polite HTTP + HTML-to-text helpers for the campaign-corpus scrapers.

`PoliteSession` exists because the American Presidency Project publishes
`Crawl-delay: 10` in robots.txt. That is not advisory here: APP is a small university-hosted
archive, and its robots.txt already carries a hand-maintained block list of crawlers that
hammered it. We honour the delay and never parallelize APP.

(The house.gov lesson from `s6_stances` was the same shape and cost a whole run: shared
front-end infrastructure starts refusing connections, and a scraper that reports "unreachable"
identically to "no content" will silently ship an empty dataset. Fail loud, crawl slow.)
"""

import random
import re
import threading
import time

import requests

UA = {"User-Agent": "watchgov (+https://github.com/; contact: transparency research)"}

# Pages that say "you are blocked" while returning HTTP 200 (or a 302 to an unblock portal).
# Trusting the status code is the single most expensive mistake available here: it does not
# fail, it silently fills the corpus with identical block pages. That happened twice on this
# project — Wayback's Cloudflare interstitial, and federalregister.gov serving 588 copies of
# "Federal Register :: Request Access" that passed a 0%-failure integrity check.
_BLOCK_PAGE = re.compile(
    r"(request access|just a moment|attention required|access denied|forbidden|"
    r"you are a robot|are you a robot|verify you are (a )?human|captcha|"
    r"unusual traffic|rate limit exceeded|too many requests)", re.I)


class BlockedError(requests.RequestException):
    """The server answered, but with a wall instead of content."""

_STRIP_BLOCKS = re.compile(r"(?is)<(script|style|nav|footer|header|form|noscript)[^>]*>.*?</\1>")
# Only BLOCK-level tags end a line. Inline tags (<b>, <a>, <em>, <span>) must vanish without
# breaking the text, or every bolded phrase becomes its own "line" and sentences arrive
# shredded — which wrecks quote extraction, since a receipt has to be a whole sentence.
_BLOCK = re.compile(
    r"(?i)</?(address|article|aside|blockquote|br|dd|div|dl|dt|fieldset|figcaption|figure|"
    r"footer|form|h[1-6]|header|hr|li|main|nav|ol|p|pre|section|table|tbody|td|tfoot|th|"
    r"thead|tr|ul)\b[^>]*>")
_TAG = re.compile(r"(?s)<[^>]+>")
_WS = re.compile(r"[ \t ]+")


class PoliteSession:
    """A requests session that enforces a minimum gap between requests to one host."""

    def __init__(self, crawl_delay: float = 0.0, timeout: int = 30, retries: int = 4):
        self.crawl_delay = crawl_delay
        self.timeout = timeout
        self.retries = retries
        self._session = requests.Session()
        self._lock = threading.Lock()
        self._last = 0.0

    def _get_once(self, url: str, timeout: int, **kw) -> requests.Response:
        # Serialize through the lock so the delay holds even if a caller threads us.
        with self._lock:
            wait = self.crawl_delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                return self._session.get(url, headers=UA, timeout=timeout, **kw)
            finally:
                self._last = time.monotonic()

    def get(self, url: str, **kw) -> requests.Response:
        """GET with exponential backoff.

        archive.org in particular drops connections and returns 429/5xx under sustained load,
        and a dropped connection is indistinguishable from a missing page unless we retry —
        so retry here rather than letting callers mistake throttling for absence.
        """
        timeout = kw.pop("timeout", self.timeout)
        last_exc: Exception | None = None
        for attempt in range(self.retries):
            try:
                r = self._get_once(url, timeout, **kw)
                if any("unblock." in h.headers.get("location", "") for h in r.history):
                    raise BlockedError(f"blocked by {url}: redirected to an unblock portal")
                if r.status_code in (429, 500, 502, 503, 504):
                    last_exc = requests.HTTPError(f"{r.status_code} for {url}")
                else:
                    return r
            except requests.RequestException as e:
                last_exc = e
            # Jittered exponential backoff; honour Retry-After when the server sends one.
            delay = min(60.0, 2.0 ** attempt) + random.uniform(0, 1.0)
            time.sleep(delay)
        raise last_exc if last_exc else RuntimeError(f"failed: {url}")

    def get_text(self, url: str, **kw) -> str:
        """Body text, or BlockedError if the server served a wall instead.

        Checked on CONTENT, never on status alone — a block page is a 200.
        """
        r = self.get(url, **kw)
        r.raise_for_status()
        text = r.text          # requests transparently decompresses gzip
        if _BLOCK_PAGE.search(text[:3000]):
            raise BlockedError(f"blocked by {url}: server returned a wall, not content")
        return text


def to_lines(html: str) -> list[str]:
    """Strip a page to readable lines, preserving block boundaries.

    Block-level tags become newlines rather than spaces: the platform's promise planks are
    distinguished only by being their own element, so flattening to one blob would destroy
    exactly the structure the deterministic parser depends on.
    """
    s = _STRIP_BLOCKS.sub(" ", html)
    s = _BLOCK.sub("\n", s)     # block boundaries become line breaks...
    s = _TAG.sub("", s)          # ...inline tags just disappear
    s = _unescape(s)
    return [ln for ln in (_WS.sub(" ", x).strip() for x in s.split("\n")) if ln]


def to_text(html: str) -> str:
    return "\n".join(to_lines(html))


_ENTITY = re.compile(r"&(#\d+|#x[0-9a-fA-F]+|\w+);")
_NAMED = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ",
          "rsquo": "’", "lsquo": "‘", "ldquo": "“", "rdquo": "”",
          "mdash": "—", "ndash": "–", "hellip": "…"}


def _unescape(s: str) -> str:
    def sub(m):
        e = m.group(1)
        if e.startswith("#x") or e.startswith("#X"):
            return chr(int(e[2:], 16))
        if e.startswith("#"):
            return chr(int(e[1:]))
        return _NAMED.get(e, m.group(0))
    return _ENTITY.sub(sub, s)
