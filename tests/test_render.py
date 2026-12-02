"""Tests for agent.render Rich CLI output helpers."""

from __future__ import annotations

from rich.console import Console

from agent.render import render_event, render_plan, render_plan_diff
from agent.schemas import EventType, Plan, Step, StepKind, ToolName, TraceEvent


def _plan(rev: int = 0, extra: bool = False) -> Plan:
    steps = [
        Step(id="S1", title="Interpret", kind=StepKind.LLM, success_criteria="ok"),
        Step(
            id="S2",
            title="Search" if not extra else "Search broad",
            kind=StepKind.TOOL,
            tool=ToolName.DATASET_SEARCH,
            depends_on=["S1"],
            success_criteria="ok",
        ),
    ]
    if extra:
        steps.append(
            Step(
                id="S3",
                title="Write report",
                kind=StepKind.REPORT,
                depends_on=["S2"],
                success_criteria="ok",
            )
        )
    return Plan(goal="CO2", assumptions=["Global scope"], steps=steps, revision=rev)


def test_render_plan_and_diff() -> None:
    console = Console(record=True, width=120)
    old = _plan(rev=0, extra=False)
    new = _plan(rev=1, extra=True)

    render_plan(old, console)
    render_plan_diff(old, new, console)

    out = console.export_text()
    assert "Global scope" in out
    assert "S1" in out
    assert "+ S3: Write report" in out
    assert "~ S2: Search -> Search broad" in out


def test_render_events_covers_all_types() -> None:
    console = Console(record=True, width=120)
    events = [
        TraceEvent(run_id="r1", seq=1, type=EventType.RUN_STARTED, data={"goal": "CO2"}),
        TraceEvent(run_id="r1", seq=2, type=EventType.PLAN_CREATED, data={"step_count": 3}),
        TraceEvent(
            run_id="r1",
            seq=3,
            type=EventType.CHAOS_INJECTED,
            data={"scenario": "dead_link", "detail": "404"},
        ),
        TraceEvent(
            run_id="r1",
            seq=4,
            type=EventType.ERROR_DETECTED,
            step_id="S4",
            data={"kind": "dead_link", "message": "404", "strategy": "dataset_fallback"},
        ),
        TraceEvent(
            run_id="r1",
            seq=5,
            type=EventType.RECOVERY_RESULT,
            step_id="S4",
            data={"strategy": "dataset_fallback", "attempt": 1, "detail": "Switched candidate"},
        ),
        TraceEvent(run_id="r1", seq=6, type=EventType.RUN_FINISHED, data={"status": "completed"}),
    ]
    for ev in events:
        render_event(ev, console)

    text = console.export_text()
    assert "CHAOS_INJECTED" in text
    assert "ERROR_DETECTED" in text
    assert "RECOVERY_RESULT" in text
    assert "completed" in text
