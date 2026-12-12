"""The shared LLM call layer and the run spend ceiling.

These tests exist because of one incident: the OpenRouter account ran out of credit, every
call started returning 402, each stage swallowed it into an empty result, and the pipeline
reported "the gate is unreliable" — which read like a concurrency bug and was chased as one
for an afternoon. The behaviours below are the ones that would have named the real cause in
the first minute, so they are pinned rather than left to a code comment.
"""

import pytest
from pydantic import BaseModel

from services.executive import budget
from services.executive.llm import (LlmFailure, TerminalLlmError, call_structured,
                                    is_terminal)


class _Answer(BaseModel):
    value: str


class FakeLlm:
    """Raises `errors` in order, then returns an answer. Counts calls."""

    def __init__(self, *errors, answer="ok"):
        self.errors, self.answer, self.calls = list(errors), answer, 0

    def structured_completion(self, **_):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return _Answer(value=self.answer)


@pytest.fixture(autouse=True)
def _no_budget():
    """Each test opts into a ceiling; none inherits one from another test."""
    budget.configure(None)
    yield
    budget.configure(None)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr("services.executive.llm.time.sleep", lambda _s: None)


# ── terminal vs transient ────────────────────────────────────────────────────

@pytest.mark.parametrize("code", ["401", "402", "403", "404"])
def test_terminal_http_codes_raise_and_are_not_retried(code):
    """The incident itself: a 402 must abort loudly, not retry into a swallowed empty result."""
    llm = FakeLlm(RuntimeError(f"HTTP {code} from provider"))
    with pytest.raises(TerminalLlmError):
        call_structured(llm, "sys", "user", _Answer)
    assert llm.calls == 1, "a terminal refusal was retried; retrying only multiplies the noise"


def test_transient_failure_is_retried_then_succeeds():
    llm = FakeLlm(RuntimeError("503 upstream hiccup"))
    result = call_structured(llm, "sys", "user", _Answer)
    assert result.value == "ok"
    assert llm.calls == 2


def test_exhausted_retries_return_a_falsy_failure_that_still_says_why():
    llm = FakeLlm(*[RuntimeError("malformed JSON")] * 3)
    result = call_structured(llm, "sys", "user", _Answer, retries=2)
    assert isinstance(result, LlmFailure)
    assert not result, "callers write `if result:` — a failure must be falsy"
    # A bare `None` here is what made the original failure unreadable.
    assert "malformed JSON" in str(result)


def test_rate_limit_is_not_mistaken_for_a_terminal_code():
    """429 contains no terminal code, but '404' appearing inside a message would. Be exact."""
    assert not is_terminal(RuntimeError("429 Too Many Requests"))
    assert is_terminal(RuntimeError("402 Payment Required"))


# ── the spend ceiling ────────────────────────────────────────────────────────

class FakeService:
    def __init__(self, cost):
        self.cost, self.model = cost, "x-ai/grok-4.3"
        self.prompt_tokens = self.completion_tokens = 0


def test_ceiling_stops_the_next_call_rather_than_the_current_one():
    budget.configure(1.00)
    budget.track(FakeService(cost=1.50))
    llm = FakeLlm()
    with pytest.raises(budget.BudgetExceeded):
        call_structured(llm, "sys", "user", _Answer)
    assert llm.calls == 0, "work already paid for should not be blocked, but new work must be"


def test_under_the_ceiling_calls_proceed():
    budget.configure(10.00)
    budget.track(FakeService(cost=0.25))
    assert call_structured(FakeLlm(), "sys", "user", _Answer).value == "ok"


def test_unconfigured_budget_never_blocks():
    """A stage run outside the runner (a test, a REPL) must not need a ceiling to work."""
    assert call_structured(FakeLlm(), "sys", "user", _Answer).value == "ok"


def test_untracked_services_undercount_rather_than_overcount():
    """Forgetting `track()` is the expected human error; it must not fabricate spend."""
    budget.configure(1.00)
    assert budget.active().spent() == 0.0
    call_structured(FakeLlm(), "sys", "user", _Answer)  # does not raise
