"""Tests for agent.planner plan generation, cycle repair, and status reset."""

from __future__ import annotations

import json
from pathlib import Path

from agent.budget import Budget
from agent.config import Settings
from agent.llm import FakeLLM
from agent.planner import make_plan
from agent.schemas import StepStatus
from agent.tools.dataset_search import DatasetSearchTool
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


def _sample_plan_dict(*, cycle: bool = False, done_status: bool = False) -> dict[str, object]:
    status = "done" if done_status else "pending"
    return {
        "goal": "Analyze some data",
        "assumptions": ["Defaulting to global CO2 emissions trends 2000-2023"],
        "rationale": "Standard pipeline",
        "revision": 3,
        "steps": [
            {
                "id": "S1",
                "title": "Interpret goal",
                "kind": "llm",
                "tool": None,
                "depends_on": ["S2"] if cycle else [],
                "success_criteria": "Queries defined",
                "status": status,
                "args_hint": {"task": "interpret"},
            },
            {
                "id": "S2",
                "title": "Search datasets",
                "kind": "tool",
                "tool": "dataset_search",
                "depends_on": ["S1"],
                "success_criteria": "Candidates found",
                "status": status,
            },
            {
                "id": "S3",
                "title": "Write report",
                "kind": "report",
                "tool": None,
                "depends_on": ["S2"],
                "success_criteria": "Report written",
                "status": status,
            },
        ],
    }


def test_make_plan_resets_statuses_and_preserves_assumptions(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    reg = ToolRegistry()
    reg.register(DatasetSearchTool())
    llm = FakeLLM([json.dumps(_sample_plan_dict(done_status=True))])

    plan = make_plan(
        "analyze some data",
        llm=llm,
        registry=reg,
        budget=Budget(Settings(), tracer=tracer),
        tracer=tracer,
    )
    tracer.close()

    assert plan.revision == 0
    assert len(plan.assumptions) == 1
    assert all(s.status == StepStatus.PENDING for s in plan.steps)
    assert "dataset_search" in llm.calls[0]["system"]


def test_make_plan_repairs_cyclic_plan_via_reask(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    reg = ToolRegistry()
    reg.register(DatasetSearchTool())
    llm = FakeLLM(
        [
            json.dumps(_sample_plan_dict(cycle=True)),
            json.dumps(_sample_plan_dict(cycle=False)),
        ]
    )

    plan = make_plan(
        "CO2 emissions",
        llm=llm,
        registry=reg,
        budget=Budget(Settings(), tracer=tracer),
        tracer=tracer,
    )
    tracer.close()

    assert len(llm.calls) == 2
    assert len(plan.steps) == 3
    assert [s.id for s in plan.topological_order()] == ["S1", "S2", "S3"]
