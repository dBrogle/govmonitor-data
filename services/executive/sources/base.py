"""The adapter seam that makes this pipeline executive-generic.

Every stage downstream of E1/E2 sees only `Statement`, `Action` and `CommitmentFrame`. Adding
a governor — or Trump's 2016 cycle, for which APP has 868 documents — is a new adapter plus a
descriptor row in `executives.json`, with no change to any stage.
"""

from datetime import date
from typing import Iterable, Protocol

from ..models import Action, Statement


class SourceAdapter(Protocol):
    """Where one executive's promises and acts come from."""

    def list_promises(self, before: date) -> Iterable[Statement]:
        """Pre-election material. `before` is the election date — nothing later is a campaign
        promise, and the temporal rule downstream depends on that being enforced here."""
        ...

    def list_actions(self, since: date) -> Iterable[Action]:
        """Acts taken in office, on or after `since` (the term start)."""
        ...
