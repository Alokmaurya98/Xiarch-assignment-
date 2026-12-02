"""Tests for agent.reporter JSON, Markdown, and XSS-safe HTML generation."""

from __future__ import annotations

from pathlib import Path

from agent.errors import ErrorKind, Recovery
from agent.executor import RunState
from agent.reporter import build_report, write_report
from agent.schemas import (
    DatasetCandidate,
    Insight,
    Plan,
    RecoveryRecord,
    Report,
    RunStatus,
    Step,
    StepKind,
    UsageSummary,
)


def _sample_state(*, status: RunStatus = RunStatus.COMPLETED) -> RunState:
    plan = Plan(
        goal="Analyze <script>alert(1)</script> CO2",
        steps=[Step(id="S1", title="Done", kind=StepKind.REPORT, success_criteria="ok")],
    )
    state = RunState(
        goal=plan.goal,
        plan=plan,
        initial_plan=plan.model_copy(deep=True),
        assumptions=["Global scope"],
        selected=DatasetCandidate(
            source="owid",
            title="Annual CO2 <b>test</b>",
            url="https://example.test/co2.csv",
            license="CC BY 4.0",
        ),
        select_reason="Direct CSV with country/year columns",
        rejected_urls=["https://example.test/bad.csv"],
        rejected_reasons={"https://example.test/bad.csv": "HTTP 404"},
        profile_clean={"rows": 100, "columns": ["country", "year", "co2"]},
        cleaning_log=["CLEAN: dropped 2 aggregate rows", "CLEAN: final_shape=(100, 3)"],
        insights=[
            Insight(
                id="I1",
                claim="CO2 reached 37.5 Gt in 2023.",
                value=37.5,
                unit="Gt",
                evidence_id="E2",
                chart="charts/trend.png",
                caveats=["Correlation is not causation"],
                grounded=True,
            )
        ],
        recoveries=[
            RecoveryRecord(
                step_id="S4",
                error_kind=ErrorKind.DEAD_LINK,
                strategy=Recovery.DATASET_FALLBACK,
                attempt=1,
                succeeded=True,
                detail="Switched to OWID",
            )
        ],
        charts=["charts/trend.png"],
        tools_used=["dataset_search", "dataset_fetch"],
        status=status,
    )
    return state


def test_reporter_completed_and_partial_reports(tmp_path: Path) -> None:
    state = _sample_state(status=RunStatus.COMPLETED)
    rep = build_report(
        state,
        status=RunStatus.COMPLETED,
        usage=UsageSummary(steps_used=5, llm_calls=3),
        duration_s=4.2,
        limitations=[],
        run_id="20261202-000000-abcd",
    )
    paths = write_report(rep, tmp_path)

    loaded = Report.model_validate_json(paths["json"].read_text(encoding="utf-8"))
    assert loaded.status == RunStatus.COMPLETED

    md = paths["md"].read_text(encoding="utf-8")
    for heading in (
        "## 1. Goal and assumptions",
        "## 2. Dataset",
        "## 3. Cleaning log",
        "## 4. Insights",
        "## 5. Execution summary",
        "## 6. Limitations and confidence",
    ):
        assert heading in md

    html = paths["html"].read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;b&gt;test&lt;/b&gt;" in html

    # Partial run report
    partial = build_report(
        _sample_state(status=RunStatus.PARTIAL),
        status=RunStatus.PARTIAL,
        usage=UsageSummary(steps_used=2),
        duration_s=1.5,
        limitations=["Budget exceeded before charting."],
        run_id="20261202-000001-ef01",
    )
    p_dir = tmp_path / "partial"
    p_paths = write_report(partial, p_dir)
    p_loaded = Report.model_validate_json(p_paths["json"].read_text(encoding="utf-8"))
    assert p_loaded.status == RunStatus.PARTIAL
    assert "Budget exceeded before charting." in p_loaded.limitations
