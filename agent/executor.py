"""Plan execution loop and step dispatchers."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable

from agent.budget import Budget
from agent.config import Settings
from agent.errors import AgentError, BudgetExceededError, ErrorInfo, ErrorKind
from agent.llm import LLMClient, complete_structured, extract_code
from agent.prompts import ANALYZE_CODE, CHART_CODE, CLEAN_CODE, EXTRACT_INSIGHTS, INTERPRET_GOAL
from agent.recovery import RecoveryManager
from agent.replanner import Replanner
from agent.schemas import (
    DatasetCandidate,
    EventType,
    Insight,
    Plan,
    RunStatus,
    Step,
    StepKind,
    StepStatus,
    ToolName,
)
from agent.state import ExecutionRecord, InterpretGoalPayload, RunState
from agent.step_gates import run_grounding_check, run_profile_step, run_quality_gate
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer
from agent.verifier import Verifier, format_profile_compact

_RESULT_LINE_RE = re.compile(r"^RESULT\s+([a-z0-9_]+)=(.+)$", re.MULTILINE)

__all__ = ["ExecutionRecord", "Executor", "RunState"]


class Executor:
    """Executes Plan DAG steps and coordinates verification, recovery, and replanning."""

    def __init__(
        self,
        *,
        llm: LLMClient,
        registry: ToolRegistry,
        verifier: Verifier,
        replanner: Replanner,
        tracer: Tracer,
        budget: Budget,
        settings: Settings,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._llm = llm
        self._verifier = verifier
        self._replanner = replanner
        self._tracer = tracer
        self._budget = budget
        self._settings = settings
        self._recovery = RecoveryManager(
            llm=llm,
            registry=registry,
            verifier=verifier,
            tracer=tracer,
            budget=budget,
            settings=settings,
            sleep_fn=sleep_fn,
        )

    def _infer_llm_task(self, step: Step) -> str:
        hint = str(step.args_hint.get("task", "")).strip().lower()
        if hint:
            return hint
        title = step.title.lower()
        if "select" in title or "candidate" in title:
            return "select_dataset"
        if "insight" in title:
            return "insights"
        return "interpret"

    def _infer_exec_purpose(self, step: Step) -> str:
        hint = str(step.args_hint.get("purpose", "")).strip().lower()
        if hint in ("clean", "analyze", "chart"):
            return hint
        title = step.title.lower()
        if "clean" in title:
            return "clean"
        if "chart" in title or "plot" in title or "visual" in title:
            return "chart"
        return "analyze"

    def _run_interpret_goal(self, state: RunState) -> str:
        payload: InterpretGoalPayload = complete_structured(
            self._llm,
            system="Interpret data goals into search queries and quantitative questions.",
            prompt=INTERPRET_GOAL.format(goal=state.goal),
            schema=InterpretGoalPayload,
            budget=self._budget,
            tracer=self._tracer,
            max_repairs=1,
        )
        state.topic = payload.topic
        state.search_queries = payload.search_queries[:3]
        state.analysis_questions = payload.analysis_questions[:5]
        for assumption in payload.assumptions:
            if assumption not in state.assumptions:
                state.assumptions.append(assumption)
        return f"Topic={state.topic!r}; {len(state.search_queries)} queries"

    def _extract_result_lines(self, state: RunState) -> str:
        lines: list[str] = []
        for eid, rec in state.executions.items():
            if rec.ok:
                for match in _RESULT_LINE_RE.finditer(rec.stdout):
                    lines.append(f"[{eid}] RESULT {match.group(1)}={match.group(2).strip()}")
        return "\n".join(lines)

    def _run_extract_insights(self, state: RunState) -> list[Insight]:
        result_lines = self._extract_result_lines(state)
        if not result_lines:
            return []
        prompt = EXTRACT_INSIGHTS.format(result_lines=result_lines, charts=json.dumps(state.charts))
        insights: list[Insight] = complete_structured(
            self._llm,
            system="Extract grounded quantitative insights strictly from RESULT lines.",
            prompt=prompt,
            schema=list[Insight],
            budget=self._budget,
            tracer=self._tracer,
            max_repairs=1,
        )
        return insights

    def _run_dataset_search(self, state: RunState, step: Step) -> ErrorInfo | None:
        queries = state.search_queries or [state.topic or state.goal]
        collected: dict[str, DatasetCandidate] = {}
        last_err: ErrorInfo | None = None
        for query in queries[:3]:
            res = self._recovery.call_with_backoff(
                state, step, ToolName.DATASET_SEARCH, {"query": query, "max_results": 8}
            )
            if res.ok and res.data is not None:
                for raw_cand in res.data.get("candidates", []):
                    cand = DatasetCandidate.model_validate(raw_cand)
                    prev = collected.get(cand.url)
                    if prev is None or cand.score > prev.score:
                        collected[cand.url] = cand
            elif res.error is not None:
                last_err = res.error
        if collected:
            state.candidates = sorted(collected.values(), key=lambda c: c.score, reverse=True)
            step.result_summary = f"Found {len(state.candidates)} candidate dataset(s)."
            return None
        return last_err or ErrorInfo(
            kind=ErrorKind.TOOL_OUTPUT_INVALID, message="No dataset candidates returned."
        )

    def _generate_code(self, state: RunState, purpose: str, *, feedback: str = "") -> str:
        if purpose == "clean":
            prompt = CLEAN_CODE.format(
                raw_path=state.raw_path or "data/raw.csv",
                encoding=state.raw_encoding,
                delimiter=repr(state.raw_delimiter or ","),
                profile=format_profile_compact(state.profile_raw or {}),
                feedback=feedback or "(none)",
            )
        elif purpose == "analyze":
            prompt = ANALYZE_CODE.format(
                analysis_questions=json.dumps(state.analysis_questions),
                profile=format_profile_compact(state.profile_clean or state.profile_raw or {}),
            )
        else:
            prompt = CHART_CODE.format(result_lines=self._extract_result_lines(state) or "(none)")
        return extract_code(
            self._recovery.call_llm_text(
                system="Write clean Python scripts using allowed data science libraries.",
                prompt=prompt,
            )
        )

    def _execute_step(self, state: RunState, step: Step) -> ErrorInfo | None:
        if step.kind == StepKind.LLM:
            task = self._infer_llm_task(step)
            if task == "interpret":
                step.result_summary = self._run_interpret_goal(state)
                return None
            if task == "select_dataset":
                chosen = self._recovery.select_candidate(state)
                step.result_summary = f"Selected {chosen.title} ({chosen.source})"
                return None
            if task == "insights":
                state.insights = self._run_extract_insights(state)
                step.result_summary = f"Proposed {len(state.insights)} insight(s)."
                return None
            return ErrorInfo(kind=ErrorKind.BAD_INPUT, message=f"Unknown LLM task: {task}")

        if step.kind == StepKind.TOOL:
            if step.tool == ToolName.DATASET_SEARCH:
                return self._run_dataset_search(state, step)
            if step.tool == ToolName.DATASET_FETCH:
                return self._recovery.fetch_with_fallback(state, step)
            if step.tool == ToolName.DATA_PROFILER:
                return run_profile_step(self._recovery, self._verifier, self._tracer, state, step)
            if step.tool == ToolName.PYTHON_EXECUTOR:
                purpose = self._infer_exec_purpose(step)
                code = self._generate_code(state, purpose)
                return self._recovery.execute_code_with_repair(state, step, purpose, code)
            return ErrorInfo(kind=ErrorKind.BAD_INPUT, message=f"Unsupported tool: {step.tool}")

        if step.kind == StepKind.VERIFY:
            hint = str(step.args_hint.get("check", "")).strip().lower()
            check = hint or ("grounding" if "ground" in step.title.lower() else "quality_gate")
            if check == "grounding":
                return run_grounding_check(
                    self._recovery,
                    self._verifier,
                    self._tracer,
                    state,
                    step,
                    self._run_extract_insights,
                )
            return run_quality_gate(
                self._recovery,
                self._verifier,
                self._tracer,
                state,
                step,
                lambda st, fb: self._generate_code(st, "clean", feedback=fb),
            )

        if step.kind == StepKind.REPORT:
            step.result_summary = "Report generation handed off to Reporter."
            return None
        return ErrorInfo(kind=ErrorKind.BAD_INPUT, message=f"Unknown step kind: {step.kind}")

    def run(self, plan: Plan, *, emit_start_events: bool = True) -> RunState:
        """Execute the plan to completion, recovery, replan, or honest partial finish."""
        state = RunState(
            goal=plan.goal,
            plan=plan,
            initial_plan=plan.model_copy(deep=True),
            assumptions=list(plan.assumptions),
        )
        if emit_start_events:
            self._tracer.emit(EventType.RUN_STARTED, goal=plan.goal)
            self._tracer.emit(
                EventType.PLAN_CREATED,
                step_count=len(plan.steps),
                revision=plan.revision,
                plan=plan.model_dump(mode="json"),
            )

        try:
            self._budget.check()
            while not state.plan.all_done():
                ready = state.plan.ready()
                if not ready:
                    if state.replans < self._settings.max_replans:
                        state.plan = self._replanner.replan(
                            state, "No ready steps remaining; previous step blocked."
                        )
                        continue
                    state.limitations.append("Plan blocked with no ready steps remaining.")
                    state.status = RunStatus.PARTIAL
                    break

                step = ready[0]
                self._budget.count_step()
                step.status, step.attempts = StepStatus.RUNNING, step.attempts + 1
                self._tracer.emit(
                    EventType.STEP_STARTED,
                    step_id=step.id,
                    title=step.title,
                    kind=step.kind.value,
                    tool=step.tool.value if step.tool else None,
                )
                state.recent_events.append(f"STEP_STARTED {step.id}: {step.title}")

                try:
                    err = self._execute_step(state, step)
                except BudgetExceededError:
                    raise
                except AgentError as exc:
                    err = exc.to_info()

                if err is None:
                    step.status = StepStatus.DONE
                    self._tracer.emit(
                        EventType.STEP_FINISHED,
                        step_id=step.id,
                        status=step.status.value,
                        summary=step.result_summary or "",
                    )
                    state.recent_events.append(f"STEP_FINISHED {step.id}: ok")
                    continue

                step.status, step.error = StepStatus.FAILED, err
                self._tracer.emit(
                    EventType.STEP_FINISHED,
                    step_id=step.id,
                    status=step.status.value,
                    summary=err.message,
                )
                state.recent_events.append(f"STEP_FAILED {step.id}: {err.message}")
                if state.replans < self._settings.max_replans:
                    state.plan = self._replanner.replan(state, err)
                    continue
                state.limitations.append(f"Step {step.id} failed: {err.message}")
                state.status = (
                    RunStatus.PARTIAL
                    if (state.insights or state.clean_path or state.raw_path)
                    else RunStatus.FAILED
                )
                break
        except BudgetExceededError as exc:
            state.limitations.append(f"Budget exceeded: {exc.message}")
            state.status = (
                RunStatus.PARTIAL if (state.insights or state.raw_path) else RunStatus.FAILED
            )
        except AgentError as exc:
            state.limitations.append(f"Run halted due to {exc.kind.value}: {exc.message}")
            state.status = RunStatus.PARTIAL if state.insights else RunStatus.FAILED

        if state.status == RunStatus.COMPLETED and not state.insights:
            state.status = RunStatus.PARTIAL
            state.limitations.append("Run finished without grounded insights.")
        return state
