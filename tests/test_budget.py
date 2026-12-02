"""Tests for agent.budget enforcement and warning thresholds."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.budget import Budget
from agent.config import Settings
from agent.errors import BudgetExceededError
from agent.schemas import EventType, TraceEvent
from agent.tracing import Tracer


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def test_step_budget_warns_once_and_trips(tmp_path: Path) -> None:
    settings = Settings(max_steps=5, max_llm_calls=10, max_wall_seconds=100.0)
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)

    budget = Budget(settings, tracer=tracer, clock=FakeClock())
    for _ in range(5):
        budget.count_step()

    warnings = [e for e in events if e.type == EventType.BUDGET_WARNING]
    assert len(warnings) == 1
    assert warnings[0].data["resource"] == "steps"

    with pytest.raises(BudgetExceededError):
        budget.count_step()

    tracer.close()


def test_llm_call_budget_warns_once_and_trips(tmp_path: Path) -> None:
    settings = Settings(max_steps=20, max_llm_calls=5, max_wall_seconds=100.0)
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)

    budget = Budget(settings, tracer=tracer, clock=FakeClock())
    for _ in range(5):
        budget.count_llm_call(input_tokens=100, output_tokens=50)

    warnings = [e for e in events if e.type == EventType.BUDGET_WARNING]
    assert len(warnings) == 1
    assert warnings[0].data["resource"] == "llm_calls"

    with pytest.raises(BudgetExceededError):
        budget.count_llm_call()

    usage = budget.usage()
    assert usage.llm_calls == 5
    assert usage.input_tokens == 500
    assert usage.output_tokens == 250
    assert usage.estimated_cost_usd > 0
    tracer.close()


def test_wall_clock_budget_warns_once_and_trips(tmp_path: Path) -> None:
    clock = FakeClock(start=10.0)
    settings = Settings(max_steps=20, max_llm_calls=20, max_wall_seconds=10.0)
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)

    budget = Budget(settings, tracer=tracer, clock=clock)
    clock.now = 18.0  # 80%
    budget.check()
    clock.now = 19.0  # still < 100%, should not emit second warning
    budget.check()

    warnings = [e for e in events if e.type == EventType.BUDGET_WARNING]
    assert len(warnings) == 1
    assert warnings[0].data["resource"] == "wall_seconds"

    clock.now = 20.0  # 100%
    with pytest.raises(BudgetExceededError):
        budget.check()

    tracer.close()


def test_tool_retry_replan_counters() -> None:
    budget = Budget(Settings(), clock=FakeClock())
    budget.count_tool_call()
    budget.count_tool_call()
    budget.count_retry()
    budget.count_replan()
    u = budget.usage()
    assert u.tool_calls == 2
    assert u.retries == 1
    assert u.replans == 1
