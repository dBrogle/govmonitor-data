"""US federal executive adapter: composes the three campaign-promise sources.

Promise side (this module):
  - 2024 Republican Party Platform → the 20 promises        [seed]
  - Agenda47 (via Wayback)         → ~68 policy pages       [seed]
  - American Presidency Project    → campaign speeches      [corroboration only]

Action side lives in E2 (Federal Register + Congress.gov) and is added here later.
"""

from datetime import date, datetime
from typing import Iterable

from ..models import Statement
from . import agenda47, app_speeches, platform
from .http import PoliteSession

# archive.org tolerates a modest pace but drops connections under load; APP publishes
# Crawl-delay: 10 and means it. Separate sessions so one host's limit never throttles another.
WAYBACK_DELAY = 1.5
APP_DELAY = app_speeches.CRAWL_DELAY


class FederalExecutiveAdapter:
    """Promise sources for a US president's campaign."""

    def __init__(self, *, campaign_start: str, person_id: str = app_speeches.TRUMP_PERSON_ID,
                 include_speeches: bool = True, **action_side):
        # `adapter_config` is one blob shared by the promise side (E1) and the action side
        # (E2) — keys like `congress` and `fr_president_slug` belong to E2 and are accepted
        # and ignored here rather than forcing the descriptor to be split in two.
        self.campaign_start = campaign_start        # ISO; earliest promise we consider
        self.person_id = person_id
        self.include_speeches = include_speeches
        self._wayback = PoliteSession(crawl_delay=WAYBACK_DELAY, retries=5)
        self._app = PoliteSession(crawl_delay=APP_DELAY, retries=4)
        # source -> {item: reason}. Reasons let E1 tell a scraping failure (which
        # should fail the run) from a page that legitimately has nothing to read.
        self.failures: dict[str, dict[str, str]] = {}

    def list_promises(self, before: date) -> Iterable[Statement]:
        out: list[Statement] = []

        # Platform: deterministic parse, raises loudly if it doesn't recover exactly 20.
        out.extend(platform.fetch_platform_promises(self._app))

        a47, a47_skipped = agenda47.fetch_agenda47(self._wayback)
        self.failures["agenda47"] = a47_skipped
        out.extend(a47)

        if self.include_speeches:
            speeches, sp_failed = app_speeches.fetch_speeches(
                self._app,
                start=_us_date(self.campaign_start),
                end=_us_date(before.isoformat()),
                person=self.person_id,
            )
            self.failures["app_speeches"] = {p: "unreachable" for p in sp_failed}
            out.extend(speeches)

        # Enforce the temporal rule at the source: nothing dated after the election is a
        # campaign promise. Undated items are kept — Agenda47 pages carry dates, and a
        # speech without one is still corroboration.
        cutoff = before.isoformat()
        return [s for s in out if s.date is None or s.date <= cutoff]


def _us_date(iso: str) -> str:
    """APP's advanced search wants MM-DD-YYYY."""
    return datetime.fromisoformat(iso).strftime("%m-%d-%Y")
