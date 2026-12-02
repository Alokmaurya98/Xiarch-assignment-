"""Planning module converting a user goal into a validated DAG Plan."""

from __future__ import annotations

from agent.budget import Budget
from agent.llm import LLMClient, complete_structured
from agent.prompts import PLANNER_SYSTEM, STANDARD_PIPELINE
from agent.schemas import Plan, StepStatus
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


def make_plan(
    goal: str,
    *,
    llm: LLMClient,
    registry: ToolRegistry,
    budget: Budget,
    tracer: Tracer,
) -> Plan:
    """Ask the LLM for a structured Plan and normalize initial step statuses."""
    tool_names = ", ".join(name.value for name in registry.names())
    system = PLANNER_SYSTEM.format(
        tool_names=tool_names or "none",
        tool_descriptions=registry.describe() or "- (no tools registered)",
        pipeline=STANDARD_PIPELINE,
    )
    prompt = f"User goal: {goal}\nProduce the JSON execution plan."
    plan: Plan = complete_structured(
        llm,
        system=system,
        prompt=prompt,
        schema=Plan,
        budget=budget,
        tracer=tracer,
        max_repairs=1,
    )
    for step in plan.steps:
        step.status = StepStatus.PENDING
        step.attempts = 0
        step.result_summary = None
        step.error = None
    plan.revision = 0
    return plan
