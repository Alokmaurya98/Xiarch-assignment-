"""Tests for agent.replanner preserving DONE steps and honoring max_replans."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent.budget import Budget
from agent.config import Settings
from agent.errors import BudgetExceededError, ErrorInfo, ErrorKind
from agent.llm import FakeLLM
from agent.replanner import Replanner
from agent.schemas import (
    DatasetCandidate,
    EventType,
    Plan,
    Step,
    StepKind,
    StepStatus,
    ToolName,
    TraceEvent,
)
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


@dataclass
class _FakeState:
    goal: str
    plan: Plan
    topic: str = "co2"
    search_queries: list[str] = field(default_factory=lambda: ["co2"])
    rejected_urls: list[str] = field(default_factory=list)
    candidates: list[DatasetCandidate] = field(default_factory=list)
    raw_path: str | None = None
    clean_path: str | None = None
    executions: dict[str, Any] = field(default_factory=dict)
    recent_events: list[str] = field(default_factory=list)
    recoveries: list[Any] = field(default_factory=list)
    replans: int = 0


def test_replanner_keeps_done_steps_and_enforces_cap(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)
    settings = Settings(max_replans=1)
    budget = Budget(settings, tracer=tracer)
    reg = ToolRegistry()

    initial = Plan(
        goal="CO2",
        steps=[
            Step(
                id="S1",
                title="Interpret",
                kind=StepKind.LLM,
                success_criteria="ok",
                status=StepStatus.DONE,
                attempts=1,
                result_summary="done",
            ),
            Step(
                id="S2",
                title="Search",
                kind=StepKind.TOOL,
                tool=ToolName.DATASET_SEARCH,
                depends_on=["S1"],
                success_criteria="ok",
                status=StepStatus.FAILED,
            ),
        ],
    )
    state = _FakeState(goal="CO2", plan=initial)

    revised_json = json.dumps(
        {
            "goal": "CO2",
            "rationale": "Try broader query",
            "steps": [
                {
                    "id": "S1",
                    "title": "Interpret",
                    "kind": "llm",
                    "tool": None,
                    "depends_on": [],
                    "success_criteria": "ok",
                    "status": "pending",  # LLM tried to reset S1; replanner must keep DONE
                },
                {
                    "id": "S2",
                    "title": "Search broader",
                    "kind": "tool",
                    "tool": "dataset_search",
                    "depends_on": ["S1"],
                    "success_criteria": "ok",
                },
            ],
        }
    )

    replanner = Replanner(
        llm=FakeLLM([revised_json]),
        registry=reg,
        budget=budget,
        tracer=tracer,
        settings=settings,
    )
    new_plan = replanner.replan(
        state, ErrorInfo(kind=ErrorKind.TOOL_OUTPUT_INVALID, message="no results")
    )
    assert new_plan.revision == 1
    assert new_plan.get("S1").status == StepStatus.DONE
    assert new_plan.get("S2").status == StepStatus.PENDING
    assert state.replans == 1
    assert any(e.type == EventType.PLAN_REVISED for e in events)

    with pytest.raises(BudgetExceededError):
        replanner.replan(state, "another failure")
    tracer.close()
