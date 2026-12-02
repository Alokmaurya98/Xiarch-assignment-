"""Tests for evals/run_eval.py metrics extraction and markdown rendering."""

from __future__ import annotations

from pathlib import Path

from agent.executor import RunState
from agent.reporter import build_report, write_report
from agent.schemas import EventType, Insight, Plan, RunStatus, Step, StepKind, UsageSummary
from agent.tracing import Tracer
from evals.run_eval import compute_metrics_from_run, render_results_markdown, run_offline_suite


def test_offline_8_goal_suite(tmp_path: Path) -> None:
    import yaml

    goals = yaml.safe_load(Path("evals/goals.yaml").read_text(encoding="utf-8"))
    metrics = run_offline_suite(goals, tmp_path)
    assert len(metrics) == 8
    by_id = {m.goal_id: m for m in metrics}
    assert by_id["co2_trends"].completed is True
    assert by_id["niche_unfindable"].status in ("partial", "failed")
    assert by_id["chaos_dead_link"].recoveries >= 1
    assert by_id["chaos_code_bug"].code_repairs >= 1


def test_eval_metrics_and_markdown(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    tracer.emit(EventType.RUN_STARTED, goal="CO2")
    tracer.emit(
        EventType.VERIFIER_DECISION,
        step_id="S12",
        check="grounding",
        ok=True,
        action="ok",
        reasons=["2/2 insights grounded."],
    )
    tracer.emit(
        EventType.RECOVERY_STARTED,
        step_id="S9",
        strategy="code_repair",
        attempt=1,
    )
    tracer.emit(EventType.RUN_FINISHED, status="completed")
    tracer.close()

    plan = Plan(
        goal="CO2",
        steps=[Step(id="S1", title="Done", kind=StepKind.REPORT, success_criteria="ok")],
    )
    state = RunState(
        goal="CO2",
        plan=plan,
        initial_plan=plan,
        insights=[
            Insight(id="I1", claim="Val 10", value=10, evidence_id="E1", grounded=True),
            Insight(id="I2", claim="Val 20", value=20, evidence_id="E1", grounded=True),
        ],
    )
    rep = build_report(
        state,
        status=RunStatus.COMPLETED,
        usage=UsageSummary(llm_calls=4, input_tokens=100, output_tokens=50),
        duration_s=2.5,
        limitations=[],
        run_id=tracer.run_id,
    )
    write_report(rep, tracer.run_dir)

    m = compute_metrics_from_run("co2_test", tracer.run_dir)
    assert m.completed is True
    assert m.schema_valid is True
    assert m.grounding_pass_rate == "2/2 (100%)"
    assert m.code_repairs == 1

    md = render_results_markdown([m], mode="unit-test")
    assert "`co2_test`" in md
    assert "2/2 (100%)" in md
