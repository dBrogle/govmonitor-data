"""One way to call an LLM, for every stage in this pipeline.

Written after a billing failure cost an afternoon. Each call site had grown its own error
handling: `frame_statement` retried twice with no backoff, `gate_promise` didn't retry at all,
then retried without backoff, `verify` swallowed everything and returned `[]`. When the
OpenRouter account ran out of credit, every one of them turned a `402 Payment Required` into a
silent empty result — and the stage reported "the gate is unreliable", which sent me hunting a
concurrency bug that did not exist.

Two rules come out of that, and they are the whole point of this module:

  1. **Never swallow a terminal error.** A 401/402/403/404 will not succeed on retry, so it is
     re-raised for the stage to surface. Retrying it just multiplies the noise hiding the cause.
  2. **A swallowed failure must still be visible.** Transient failures return a `LlmFailure`
     carrying the exception, rather than a bare `None` that reads like "no result".
"""

import random
import time
from dataclasses import dataclass
from typing import Type, TypeVar

from pydantic import BaseModel

from . import budget

T = TypeVar("T", bound=BaseModel)

# HTTP codes no amount of retrying fixes: bad key, no credit, forbidden, wrong model.
TERMINAL_CODES = ("401", "402", "403", "404")

DEFAULT_RETRIES = 2
MAX_BACKOFF_SECONDS = 8.0


class TerminalLlmError(RuntimeError):
    """The API refused in a way retrying cannot fix. Stages should let this abort the run."""


@dataclass(frozen=True)
class LlmFailure:
    """A call that failed after exhausting retries. Falsy, so `if result:` still reads well."""

    error: Exception

    def __bool__(self) -> bool:
        return False

    def __str__(self) -> str:
        return f"{type(self.error).__name__}: {self.error}"


def is_terminal(exc: Exception) -> bool:
    return any(code in str(exc) for code in TERMINAL_CODES)


def call_structured(llm, system_prompt: str, user_prompt: str, response_model: Type[T],
                    *, retries: int = DEFAULT_RETRIES) -> T | LlmFailure:
    """A structured completion with uniform retry and error semantics.

    Returns the parsed model, or an `LlmFailure` describing why it could not. Raises
    `TerminalLlmError` when the API refuses in a way that will never succeed — a whole run
    failing loudly on an empty account is far better than every row quietly coming back blank.
    """
    # The run's spend ceiling, enforced here because every LLM call in the pipeline passes
    # through this function. `BudgetExceeded` is deliberately NOT caught below: it is not a
    # transient failure, and retrying it would spend past a limit we just declined to pass.
    budget.check()

    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return llm.structured_completion(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=response_model,
            )
        except Exception as exc:
            if is_terminal(exc):
                raise TerminalLlmError(
                    f"the LLM API refused the request and retrying will not help: {exc}"
                ) from exc
            last = exc
            if attempt < retries:
                # Jittered exponential backoff: a rate limit answered by an instant retry is
                # just a second rate limit.
                time.sleep(min(MAX_BACKOFF_SECONDS, 2.0 ** attempt) + random.uniform(0, 0.5))

    return LlmFailure(last or RuntimeError("call failed for an unknown reason"))
