"""Dynamic replanning when local recovery strategies are exhausted."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent.budget import Budget
from agent.config import Settings
from agent.errors import BudgetExceededError, ErrorInfo
from agent.llm import LLMClient, complete_structured
from agent.prompts import PLANNER_SYSTEM, REPLAN, STANDARD_PIPELINE
from agent.schemas import EventType, Plan, Step, StepStatus
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer

if TYPE_CHECKING:
    from agent.executor import RunState


class Replanner:
    """Revises remaining plan steps while preserving already completed work."""

    def __init__(
        self,
        *,
        llm: LLMClient,
        registry: ToolRegistry,
        budget: Budget,
        tracer: Tracer,
        settings: Settings,
    ) -> None:
        self._llm = llm
        self._registry = registry
        self._budget = budget
        self._tracer = tracer
        self._settings = settings

    def replan(self, state: RunState, reason: ErrorInfo | str) -> Plan:
        """Generate a revised Plan, keeping DONE steps intact and enforcing max_replans."""
        if state.replans >= self._settings.max_replans:
            raise BudgetExceededError(
                f"Replan limit reached ({state.replans}/{self._settings.max_replans})."
            )

        reason_text = reason.model_dump_json() if isinstance(reason, ErrorInfo) else str(reason)
        tool_names = ", ".join(name.value for name in self._registry.names())
        system = PLANNER_SYSTEM.format(
            tool_names=tool_names or "none",
            tool_descriptions=self._registry.describe() or "- (no tools registered)",
            pipeline=STANDARD_PIPELINE,
        )
        state_summary: dict[str, Any] = {
            "topic": state.topic,
            "search_queries": state.search_queries,
            "rejected_urls": state.rejected_urls,
            "candidates_left": len(
                [c for c in state.candidates if c.url not in state.rejected_urls]
            ),
            "raw_path": state.raw_path,
            "clean_path": state.clean_path,
            "executions": list(state.executions.keys()),
        }
        prompt = REPLAN.format(
            goal=state.goal,
            plan=state.plan.model_dump_json(),
            error=reason_text,
            events=state.recent_events[-8:],
            state_summary=state_summary,
            failed_strategies=[
                f"{r.error_kind.value}:{r.strategy.value}" for r in state.recoveries
            ],
        )

        revised: Plan = complete_structured(
            self._llm,
            system=system,
            prompt=prompt,
            schema=Plan,
            budget=self._budget,
            tracer=self._tracer,
            max_repairs=1,
        )

        done_by_id: dict[str, Step] = {
            s.id: s.model_copy(deep=True) for s in state.plan.steps if s.status == StepStatus.DONE
        }
        merged_steps: list[Step] = []
        seen_ids: set[str] = set()

        for step in revised.steps:
            if step.id in done_by_id:
                merged_steps.append(done_by_id[step.id])
            else:
                step.status = StepStatus.PENDING
                step.attempts = 0
                step.error = None
                step.result_summary = None
                merged_steps.append(step)
            seen_ids.add(step.id)

        # Ensure any DONE step omitted by the LLM is still preserved at the front.
        missing_done = [s for sid, s in done_by_id.items() if sid not in seen_ids]
        final_steps = missing_done + merged_steps

        new_plan = Plan(
            goal=revised.goal or state.plan.goal,
            assumptions=revised.assumptions or state.plan.assumptions,
            rationale=revised.rationale,
            steps=final_steps,
            revision=state.plan.revision + 1,
        )

        state.replans += 1
        self._budget.count_replan()
        self._tracer.emit(
            EventType.PLAN_REVISED,
            revision=new_plan.revision,
            reason=reason.message if isinstance(reason, ErrorInfo) else str(reason),
            step_count=len(new_plan.steps),
            plan=new_plan.model_dump(mode="json"),
        )
        return new_plan
