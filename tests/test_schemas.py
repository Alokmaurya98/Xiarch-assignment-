"""Tests for agent.schemas Pydantic models, DAG validation, and Report invariants."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.errors import ErrorInfo, ErrorKind
from agent.schemas import (
    DatasetCandidate,
    EventType,
    Insight,
    Plan,
    Report,
    RunStatus,
    Step,
    StepKind,
    StepStatus,
    ToolName,
    ToolResult,
    TraceEvent,
    UsageSummary,
)


def _step(
    sid: str,
    kind: StepKind = StepKind.LLM,
    tool: ToolName | None = None,
    deps: list[str] | None = None,
) -> Step:
    return Step(
        id=sid,
        title=f"Step {sid}",
        kind=kind,
        tool=tool,
        depends_on=deps or [],
        success_criteria="Done",
    )


def test_step_tool_binding_validation() -> None:
    s = _step("S1", kind=StepKind.TOOL, tool=ToolName.DATASET_SEARCH)
    assert s.tool == ToolName.DATASET_SEARCH

    with pytest.raises(ValidationError):
        _step("S1", kind=StepKind.TOOL, tool=None)

    with pytest.raises(ValidationError):
        _step("S1", kind=StepKind.LLM, tool=ToolName.DATASET_SEARCH)


def test_plan_and_step_ignore_unknown_keys() -> None:
    plan = Plan.model_validate(
        {
            "goal": "Analyze CO2",
            "unknown_plan_field": 123,
            "steps": [
                {
                    "id": "S1",
                    "title": "Search",
                    "kind": "tool",
                    "tool": "dataset_search",
                    "success_criteria": "Found",
                    "extra_step_hint": "ignored",
                }
            ],
        }
    )
    assert plan.goal == "Analyze CO2"
    assert len(plan.steps) == 1


def test_plan_dag_validation_and_methods() -> None:
    s1 = _step("S1", kind=StepKind.LLM)
    s2 = _step("S2", kind=StepKind.TOOL, tool=ToolName.DATASET_SEARCH, deps=["S1"])
    s3 = _step("S3", kind=StepKind.REPORT, deps=["S2"])
    plan = Plan(goal="Test", steps=[s3, s1, s2])

    assert [s.id for s in plan.topological_order()] == ["S1", "S2", "S3"]
    assert [s.id for s in plan.ready()] == ["S1"]

    plan.get("S1").status = StepStatus.DONE
    assert [s.id for s in plan.ready()] == ["S2"]
    assert not plan.all_done()

    plan.get("S2").status = StepStatus.DONE
    plan.get("S3").status = StepStatus.DONE
    assert plan.all_done()
    assert not plan.has_failed()


def test_plan_rejects_cycles_self_deps_and_duplicates() -> None:
    with pytest.raises(ValidationError):
        Plan(goal="G", steps=[_step("S1"), _step("S1")])

    with pytest.raises(ValidationError):
        Plan(goal="G", steps=[_step("S1", deps=["S1"])])

    with pytest.raises(ValidationError):
        Plan(goal="G", steps=[_step("S1", deps=["S9"])])

    with pytest.raises(ValidationError):
        Plan(
            goal="G",
            steps=[_step("S1", deps=["S2"]), _step("S2", deps=["S1"])],
        )


def test_tool_result_ok_xor_error() -> None:
    ok_res = ToolResult(tool=ToolName.DATASET_SEARCH, ok=True, data={"candidates": []})
    assert ok_res.ok

    err_res = ToolResult(
        tool=ToolName.DATASET_FETCH,
        ok=False,
        error=ErrorInfo(kind=ErrorKind.DEAD_LINK, message="404"),
    )
    assert not err_res.ok

    with pytest.raises(ValidationError):
        ToolResult(
            tool=ToolName.DATASET_FETCH,
            ok=True,
            error=ErrorInfo(kind=ErrorKind.DEAD_LINK, message="404"),
        )

    with pytest.raises(ValidationError):
        ToolResult(tool=ToolName.DATASET_FETCH, ok=False)


def test_report_honesty_invariants() -> None:
    grounded_insight = Insight(
        id="I1", claim="CO2 rose", value=37.5, unit="Gt", evidence_id="E1", grounded=True
    )
    ungrounded_insight = Insight(
        id="I2", claim="Fake", value=99.0, evidence_id="E1", grounded=False
    )

    rep = Report(
        run_id="r1",
        goal="CO2",
        status=RunStatus.COMPLETED,
        insights=[grounded_insight],
        usage=UsageSummary(),
    )
    assert rep.status == RunStatus.COMPLETED

    # Completed cannot have ungrounded insights or empty insights
    with pytest.raises(ValidationError):
        Report(
            run_id="r1",
            goal="CO2",
            status=RunStatus.COMPLETED,
            insights=[],
            usage=UsageSummary(),
        )
    with pytest.raises(ValidationError):
        Report(
            run_id="r1",
            goal="CO2",
            status=RunStatus.COMPLETED,
            insights=[grounded_insight, ungrounded_insight],
            usage=UsageSummary(),
        )

    # Partial/failed must list limitations
    with pytest.raises(ValidationError):
        Report(
            run_id="r1",
            goal="CO2",
            status=RunStatus.PARTIAL,
            limitations=[],
            usage=UsageSummary(),
        )

    partial = Report(
        run_id="r1",
        goal="CO2",
        status=RunStatus.PARTIAL,
        limitations=["Budget exceeded"],
        usage=UsageSummary(),
    )
    assert partial.limitations == ["Budget exceeded"]


def test_strict_extra_forbid_on_other_models() -> None:
    with pytest.raises(ValidationError):
        DatasetCandidate(source="owid", title="CO2", url="https://x", unknown=1)  # type: ignore[call-arg]

    ev = TraceEvent(
        run_id="r1", seq=1, type=EventType.CHAOS_INJECTED, data={"scenario": "dead_link"}
    )
    assert ev.ts.tzinfo is not None
    roundtrip = TraceEvent.model_validate_json(ev.model_dump_json())
    assert roundtrip.type == EventType.CHAOS_INJECTED
