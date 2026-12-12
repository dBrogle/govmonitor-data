"""A spend ceiling for a pipeline run.

Today's failure mode, in order: the run burned through the OpenRouter balance, every call
started returning 402, each stage swallowed that into an empty result, and the stage reported
"the gate is unreliable" — which read like a concurrency bug and was chased as one.

`services/executive/llm.py` fixes the silence. This fixes the cause: a run that is about to
cost more than intended says so and stops, rather than discovering the limit by hitting it.

Checked between calls rather than before them — a ceiling that blocks work already paid for
would be worse than none.

WHERE IT IS ENFORCED. One place: `llm.call_structured`, which every LLM call in this pipeline
goes through. The alternative was a `budget.check()` in each of the five stages that call a
model, and that version is wrong the moment someone adds a sixth — a stage with no check is
indistinguishable from a stage that cannot spend, so the omission is invisible until a run
overruns. Stages only declare `track(service)`; forgetting THAT under-counts spend, which is
the safer direction to fail.
"""

import threading


# Per-million-token fallback prices, used only when OpenRouter reports no cost for a call.
DEFAULT_RATES: dict[str, tuple[float, float]] = {
    "x-ai/grok-4.3": (3.00, 15.00),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
}


class BudgetExceeded(RuntimeError):
    """The run hit its configured spend ceiling."""


class Budget:
    """Tracks spend across the LLM services a stage uses.

    `services` are `OpenRouterService` instances, which already accumulate `cost` (OpenRouter's
    own figure) plus token counts. This reads them rather than double-counting.
    """

    def __init__(self, ceiling_usd: float | None, rates: dict[str, tuple[float, float]]):
        self.ceiling = ceiling_usd
        self.rates = rates
        self._services: list = []
        self._lock = threading.Lock()

    def track(self, service) -> None:
        with self._lock:
            self._services.append(service)

    def spent(self) -> float:
        total = 0.0
        for s in self._services:
            if getattr(s, "cost", 0.0):
                total += s.cost
                continue
            # OpenRouter does not always report a cost; fall back to token math.
            pin, pout = self.rates.get(getattr(s, "model", ""), (1.25, 2.50))
            total += s.prompt_tokens / 1e6 * pin + s.completion_tokens / 1e6 * pout
        return total

    def check(self) -> None:
        """Raise if the ceiling is passed. Safe to call from worker threads."""
        if self.ceiling is None:
            return
        spent = self.spent()
        if spent >= self.ceiling:
            raise BudgetExceeded(
                f"run spent ${spent:.2f}, at or over the ${self.ceiling:.2f} ceiling. "
                f"Raise `max_run_usd` in pipeline/config_executive.json to continue."
            )

    def summary(self) -> str:
        spent = self.spent()
        if self.ceiling is None:
            return f"${spent:.4f}"
        return f"${spent:.4f} of ${self.ceiling:.2f} ceiling"


# ── the process-wide budget ──────────────────────────────────────────────────
#
# Module state, deliberately. A run is one process running one pipeline, and threading a
# Budget through eight stages and into every helper would put a parameter on functions whose
# job has nothing to do with money. The cost of the shortcut is that two concurrent runs in
# one process would share a ceiling; nothing here does that.

_ACTIVE: Budget | None = None


def configure(ceiling_usd: float | None,
              rates: dict[str, tuple[float, float]] | None = None) -> Budget:
    """Install the ceiling for this run. Called once, by the runner."""
    global _ACTIVE
    _ACTIVE = Budget(ceiling_usd, rates or DEFAULT_RATES)
    return _ACTIVE


def active() -> Budget | None:
    return _ACTIVE


def track(service) -> None:
    """Register an LLM service so its spend counts. A no-op if no budget is configured."""
    if _ACTIVE is not None:
        _ACTIVE.track(service)


def check() -> None:
    """Raise `BudgetExceeded` if this run has hit its ceiling. A no-op if unconfigured."""
    if _ACTIVE is not None:
        _ACTIVE.check()


def summary() -> str:
    return _ACTIVE.summary() if _ACTIVE is not None else "untracked"
