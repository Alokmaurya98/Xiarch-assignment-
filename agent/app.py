"""Shared application runner wiring tools, chaos, planner, executor, and reporter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.console import Console

from agent.budget import Budget
from agent.chaos import ChaosScenario, FaultInjector
from agent.config import Settings
from agent.errors import AgentError, ErrorKind
from agent.executor import Executor, RunState
from agent.llm import LLMClient, build_client
from agent.planner import make_plan
from agent.render import render_event, render_plan, render_plan_diff
from agent.replanner import Replanner
from agent.reporter import build_report, write_report
from agent.schemas import EventType, Plan, Report, RunStatus, Step, StepKind
from agent.tools.data_profiler import DataProfilerTool
from agent.tools.dataset_fetch import DatasetFetchTool
from agent.tools.dataset_search import DatasetSearchTool
from agent.tools.python_executor import PythonExecutorTool
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer
from agent.verifier import Verifier


@dataclass(frozen=True)
class RunOutcome:
    """Result summary returned by execute_run."""

    run_id: str
    run_dir: Path
    status: RunStatus
    report: Report
    report_paths: dict[str, Path]


def build_default_registry() -> ToolRegistry:
    """Create a ToolRegistry with all four built-in data analyst tools."""
    registry = ToolRegistry()
    registry.register(DatasetSearchTool())
    registry.register(DatasetFetchTool())
    registry.register(DataProfilerTool())
    registry.register(PythonExecutorTool())
    return registry


def execute_run(
    goal: str,
    *,
    chaos: set[ChaosScenario] | None = None,
    settings: Settings | None = None,
    llm: LLMClient | None = None,
    console: Console | None = None,
    run_id: str | None = None,
    registry: ToolRegistry | None = None,
) -> RunOutcome:
    """Run the full autonomous analyst pipeline for a goal and return RunOutcome."""
    cfg = settings or Settings.from_env()
    tracer = Tracer.create(cfg.runs_dir, run_id=run_id)
    if console is not None:
        tracer.subscribe(lambda ev: render_event(ev, console))

    budget = Budget(cfg, tracer=tracer)
    base_registry = registry or build_default_registry()
    injector = FaultInjector(set(chaos or ()), tracer)
    effective_goal = injector.transform_goal(goal)
    wrapped_registry = injector.wrap(base_registry)
    llm_client = llm or build_client(cfg)
    tracer.emit(EventType.RUN_STARTED, goal=effective_goal)

    try:
        plan = make_plan(
            effective_goal,
            llm=llm_client,
            registry=wrapped_registry,
            budget=budget,
            tracer=tracer,
        )
        tracer.emit(
            EventType.PLAN_CREATED,
            step_count=len(plan.steps),
            revision=plan.revision,
            plan=plan.model_dump(mode="json"),
        )
        if console is not None:
            render_plan(plan, console)

        verifier = Verifier()
        replanner = Replanner(
            llm=llm_client,
            registry=wrapped_registry,
            budget=budget,
            tracer=tracer,
            settings=cfg,
        )
        executor = Executor(
            llm=llm_client,
            registry=wrapped_registry,
            verifier=verifier,
            replanner=replanner,
            tracer=tracer,
            budget=budget,
            settings=cfg,
        )
        state = executor.run(plan, emit_start_events=False)
        if console is not None and state.plan.revision > state.initial_plan.revision:
            render_plan_diff(state.initial_plan, state.plan, console)
    except Exception as exc:
        err_kind = exc.kind.value if isinstance(exc, AgentError) else ErrorKind.TRANSIENT.value
        tracer.emit(
            EventType.ERROR_DETECTED,
            kind=err_kind,
            message=str(exc),
            strategy="abort_partial",
        )
        fallback_plan = Plan(
            goal=effective_goal,
            steps=[Step(id="S1", title="Plan", kind=StepKind.REPORT, success_criteria="ok")],
        )
        state = RunState(
            goal=effective_goal,
            plan=fallback_plan,
            initial_plan=fallback_plan,
            status=RunStatus.FAILED,
            limitations=[f"Run aborted during planning/setup: {exc}"],
        )

    report = build_report(
        state,
        status=state.status,
        usage=budget.usage(),
        duration_s=budget.elapsed_s(),
        limitations=state.limitations,
        run_id=tracer.run_id,
    )
    report_paths = write_report(report, tracer.run_dir)
    tracer.emit(
        EventType.REPORT_READY,
        path=str(report_paths["json"]),
        status=report.status.value,
    )
    tracer.emit(
        EventType.RUN_FINISHED,
        status=report.status.value,
        duration_s=report.duration_s,
    )
    tracer.close()

    return RunOutcome(
        run_id=tracer.run_id,
        run_dir=tracer.run_dir,
        status=report.status,
        report=report,
        report_paths=report_paths,
    )


def run_agent(
    goal: str,
    chaos: list[str] | set[ChaosScenario] | None = None,
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
) -> str:
    """Convenience entrypoint returning the generated run_id."""
    parsed_chaos = {ChaosScenario(c) for c in (chaos or ())}
    outcome = execute_run(goal, chaos=parsed_chaos, settings=settings, llm=llm)
    return outcome.run_id
