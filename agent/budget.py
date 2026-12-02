"""Resource budget tracking (steps, LLM calls, wall-clock time, tokens)."""

from __future__ import annotations

import time
from collections.abc import Callable

from agent.config import Settings
from agent.errors import BudgetExceededError
from agent.schemas import EventType, UsageSummary
from agent.tracing import Tracer

# Conservative default cost estimate ($3 / 1M input, $15 / 1M output)
_INPUT_COST_PER_TOKEN = 3.0 / 1_000_000
_OUTPUT_COST_PER_TOKEN = 15.0 / 1_000_000


class Budget:
    """Tracks run resource consumption and enforces configured limits."""

    def __init__(
        self,
        settings: Settings,
        tracer: Tracer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._tracer = tracer
        self._clock = clock
        self._started_at = clock()

        self._steps = 0
        self._llm_calls = 0
        self._tool_calls = 0
        self._retries = 0
        self._replans = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._warned: set[str] = set()

    def elapsed_s(self) -> float:
        """Return elapsed wall-clock seconds since budget creation."""
        return max(0.0, self._clock() - self._started_at)

    def _warn_once(self, resource: str, used: float, limit: float) -> None:
        if resource in self._warned or limit <= 0:
            return
        if used >= 0.8 * limit:
            self._warned.add(resource)
            if self._tracer is not None:
                self._tracer.emit(
                    EventType.BUDGET_WARNING,
                    resource=resource,
                    used=used,
                    limit=limit,
                    pct=round((used / limit) * 100.0, 1),
                )

    def check(self) -> None:
        """Verify steps, LLM calls, and wall clock are within limits; warn at 80%."""
        elapsed = self.elapsed_s()
        self._warn_once("wall_seconds", elapsed, self._settings.max_wall_seconds)
        if elapsed >= self._settings.max_wall_seconds:
            raise BudgetExceededError(
                f"Wall-clock budget exceeded ({elapsed:.1f}s >= {self._settings.max_wall_seconds}s)"
            )

        self._warn_once("steps", float(self._steps), float(self._settings.max_steps))
        if self._steps > self._settings.max_steps:
            raise BudgetExceededError(
                f"Step budget exceeded ({self._steps} > {self._settings.max_steps})"
            )

        self._warn_once("llm_calls", float(self._llm_calls), float(self._settings.max_llm_calls))
        if self._llm_calls > self._settings.max_llm_calls:
            raise BudgetExceededError(
                f"LLM call budget exceeded ({self._llm_calls} > {self._settings.max_llm_calls})"
            )

    def count_step(self) -> None:
        """Record one step execution; raise BudgetExceededError if limit exceeded."""
        self.check()
        if self._steps >= self._settings.max_steps:
            raise BudgetExceededError(
                f"Step budget exceeded ({self._steps}/{self._settings.max_steps})"
            )
        self._steps += 1
        self._warn_once("steps", float(self._steps), float(self._settings.max_steps))

    def count_llm_call(self, input_tokens: int = 0, output_tokens: int = 0) -> None:
        """Record one LLM call and token usage; raise BudgetExceededError if limit exceeded."""
        self.check()
        if self._llm_calls >= self._settings.max_llm_calls:
            raise BudgetExceededError(
                f"LLM call budget exceeded ({self._llm_calls}/{self._settings.max_llm_calls})"
            )
        self._llm_calls += 1
        self._input_tokens += max(0, input_tokens)
        self._output_tokens += max(0, output_tokens)
        self._warn_once("llm_calls", float(self._llm_calls), float(self._settings.max_llm_calls))

    def count_tool_call(self) -> None:
        """Record one tool invocation."""
        self._tool_calls += 1

    def count_retry(self) -> None:
        """Record one retry attempt."""
        self._retries += 1

    def count_replan(self) -> None:
        """Record one plan revision."""
        self._replans += 1

    def usage(self) -> UsageSummary:
        """Return a snapshot of resource usage and estimated cost."""
        cost = (
            self._input_tokens * _INPUT_COST_PER_TOKEN
            + self._output_tokens * _OUTPUT_COST_PER_TOKEN
        )
        return UsageSummary(
            steps_used=self._steps,
            llm_calls=self._llm_calls,
            tool_calls=self._tool_calls,
            retries=self._retries,
            replans=self._replans,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            estimated_cost_usd=round(cost, 6),
            wall_seconds=round(self.elapsed_s(), 3),
        )
