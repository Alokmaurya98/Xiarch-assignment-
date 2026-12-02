"""Core Pydantic schemas and contracts shared across all agent modules."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agent.errors import ErrorInfo, ErrorKind, Recovery


class ToolName(StrEnum):
    """Registered tool names."""

    DATASET_SEARCH = "dataset_search"
    DATASET_FETCH = "dataset_fetch"
    DATA_PROFILER = "data_profiler"
    PYTHON_EXECUTOR = "python_executor"
    WEB_SEARCH = "web_search"


class StepKind(StrEnum):
    """Execution category for a plan step."""

    TOOL = "tool"
    LLM = "llm"
    VERIFY = "verify"
    REPORT = "report"


class StepStatus(StrEnum):
    """Lifecycle status of a plan step."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class Step(BaseModel):
    """Single step in an analysis execution plan."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=r"^S\d+$")
    title: str = Field(min_length=1)
    description: str = ""
    kind: StepKind
    tool: ToolName | None = None
    depends_on: list[str] = Field(default_factory=list)
    success_criteria: str = Field(min_length=1)
    args_hint: dict[str, Any] = Field(default_factory=dict)
    status: StepStatus = StepStatus.PENDING
    attempts: int = Field(default=0, ge=0)
    result_summary: str | None = None
    error: ErrorInfo | None = None

    @model_validator(mode="after")
    def _validate_tool_binding(self) -> Step:
        if self.kind == StepKind.TOOL and self.tool is None:
            raise ValueError("Steps with kind='tool' must specify a tool.")
        if self.kind != StepKind.TOOL and self.tool is not None:
            raise ValueError(f"Steps with kind='{self.kind}' must not specify a tool.")
        return self


class Plan(BaseModel):
    """Directed acyclic graph of steps to accomplish a goal."""

    model_config = ConfigDict(extra="ignore")

    goal: str = Field(min_length=1)
    assumptions: list[str] = Field(default_factory=list)
    rationale: str = ""
    steps: list[Step] = Field(min_length=1, max_length=25)
    revision: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_dag(self) -> Plan:
        ids = [s.id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Step ids in a plan must be unique.")
        known = set(ids)
        for step in self.steps:
            for dep in step.depends_on:
                if dep == step.id:
                    raise ValueError(f"Step {step.id} cannot depend on itself.")
                if dep not in known:
                    raise ValueError(f"Step {step.id} depends on unknown step {dep}.")
        # Ensure acyclic via topological sort
        _ = self.topological_order()
        return self

    def get(self, step_id: str) -> Step:
        """Return step by id or raise KeyError."""
        for step in self.steps:
            if step.id == step_id:
                return step
        raise KeyError(step_id)

    def ready(self) -> list[Step]:
        """Return pending steps whose dependencies are all DONE."""
        status_by_id = {s.id: s.status for s in self.steps}
        return [
            step
            for step in self.steps
            if step.status == StepStatus.PENDING
            and all(status_by_id[dep] == StepStatus.DONE for dep in step.depends_on)
        ]

    def all_done(self) -> bool:
        """Return True when every step is DONE or SKIPPED."""
        return all(s.status in (StepStatus.DONE, StepStatus.SKIPPED) for s in self.steps)

    def has_failed(self) -> bool:
        """Return True if any step has FAILED status."""
        return any(s.status == StepStatus.FAILED for s in self.steps)

    def topological_order(self) -> list[Step]:
        """Return steps in topological order; raise ValueError if a cycle exists."""
        by_id = {s.id: s for s in self.steps}
        in_degree: dict[str, int] = {s.id: len(s.depends_on) for s in self.steps}
        dependents: dict[str, list[str]] = {s.id: [] for s in self.steps}
        for step in self.steps:
            for dep in step.depends_on:
                dependents[dep].append(step.id)

        queue: deque[str] = deque(s.id for s in self.steps if in_degree[s.id] == 0)
        ordered: list[Step] = []
        while queue:
            sid = queue.popleft()
            ordered.append(by_id[sid])
            for nxt in dependents[sid]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if len(ordered) != len(self.steps):
            raise ValueError("Plan contains a dependency cycle.")
        return ordered


class ToolCall(BaseModel):
    """Structured invocation of a registered tool."""

    model_config = ConfigDict(extra="forbid")

    tool: ToolName
    args: dict[str, Any] = Field(default_factory=dict)
    step_id: str | None = None


class ToolResult(BaseModel):
    """Normalized result envelope returned by ToolRegistry.call."""

    model_config = ConfigDict(extra="forbid")

    tool: ToolName
    ok: bool
    data: dict[str, Any] | None = None
    error: ErrorInfo | None = None
    duration_ms: float = Field(default=0.0, ge=0.0)
    attempt: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _validate_ok_xor_error(self) -> ToolResult:
        if self.ok and self.error is not None:
            raise ValueError("Successful ToolResult cannot include an error.")
        if not self.ok and self.error is None:
            raise ValueError("Failed ToolResult must include an error.")
        return self


class DatasetCandidate(BaseModel):
    """Search result representing a candidate public dataset."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1)
    title: str = Field(min_length=1)
    url: str = Field(min_length=1)
    format: str = "csv"
    description: str = ""
    license: str | None = None
    size_bytes: int | None = None
    updated_at: str | None = None
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerifierAction(StrEnum):
    """Recommended action emitted by the Verifier."""

    OK = "ok"
    RETRY = "retry"
    FALLBACK = "fallback"
    REPLAN = "replan"
    ABORT_STEP = "abort_step"


class VerifierDecision(BaseModel):
    """Result of a verifier usability, quality gate, or grounding check."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    action: VerifierAction
    reasons: list[str] = Field(default_factory=list)
    feedback: str = ""


class Insight(BaseModel):
    """Single analytical insight backed by code execution output."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^I\d+$")
    claim: str = Field(min_length=1)
    value: str | int | float
    unit: str | None = None
    evidence_id: str = Field(min_length=1)
    chart: str | None = None
    caveats: list[str] = Field(default_factory=list)
    grounded: bool = False


class RecoveryRecord(BaseModel):
    """Audit record of an error detection and recovery attempt."""

    model_config = ConfigDict(extra="forbid")

    step_id: str | None = None
    error_kind: ErrorKind
    strategy: Recovery
    attempt: int = Field(default=1, ge=1)
    succeeded: bool
    detail: str = ""


class UsageSummary(BaseModel):
    """Resource and cost counters for a run."""

    model_config = ConfigDict(extra="forbid")

    steps_used: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)
    replans: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    wall_seconds: float = Field(default=0.0, ge=0.0)


class RunStatus(StrEnum):
    """Final completion status of a run."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class Report(BaseModel):
    """Final structured report enforcing grounding and honesty invariants."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    status: RunStatus
    assumptions: list[str] = Field(default_factory=list)
    dataset: dict[str, Any] = Field(default_factory=dict)
    cleaning_log: list[str] = Field(default_factory=list)
    insights: list[Insight] = Field(default_factory=list)
    charts: list[str] = Field(default_factory=list)
    initial_plan: Plan | None = None
    final_plan: Plan | None = None
    tools_used: list[str] = Field(default_factory=list)
    recoveries: list[RecoveryRecord] = Field(default_factory=list)
    usage: UsageSummary
    duration_s: float = Field(default=0.0, ge=0.0)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_honesty_rule(self) -> Report:
        if self.status == RunStatus.COMPLETED:
            if not self.insights:
                raise ValueError("A completed report must include at least one insight.")
            if any(not ins.grounded for ins in self.insights):
                raise ValueError("A completed report cannot contain ungrounded insights.")
        elif self.status in (RunStatus.PARTIAL, RunStatus.FAILED):
            if not self.limitations:
                raise ValueError("A partial or failed report must list at least one limitation.")
        return self


class EventType(StrEnum):
    """All trace event types emitted onto trace.jsonl."""

    RUN_STARTED = "RUN_STARTED"
    PLAN_CREATED = "PLAN_CREATED"
    PLAN_REVISED = "PLAN_REVISED"
    STEP_STARTED = "STEP_STARTED"
    STEP_FINISHED = "STEP_FINISHED"
    TOOL_CALLED = "TOOL_CALLED"
    TOOL_RESULT = "TOOL_RESULT"
    LLM_CALLED = "LLM_CALLED"
    CHAOS_INJECTED = "CHAOS_INJECTED"
    ERROR_DETECTED = "ERROR_DETECTED"
    RECOVERY_STARTED = "RECOVERY_STARTED"
    RECOVERY_RESULT = "RECOVERY_RESULT"
    VERIFIER_DECISION = "VERIFIER_DECISION"
    BUDGET_WARNING = "BUDGET_WARNING"
    REPORT_READY = "REPORT_READY"
    RUN_FINISHED = "RUN_FINISHED"


class TraceEvent(BaseModel):
    """Single event in runs/<run_id>/trace.jsonl."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    type: EventType
    step_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ts")
    @classmethod
    def _ensure_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=UTC)
        return v
