"""Shared run state and LLM payload models for Executor and RecoveryManager."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent.schemas import (
    DatasetCandidate,
    Insight,
    Plan,
    RecoveryRecord,
    RunStatus,
)


class InterpretGoalPayload(BaseModel):
    """Structured output schema for the interpret-goal LLM step."""

    model_config = ConfigDict(extra="ignore")

    topic: str = Field(min_length=1)
    search_queries: list[str] = Field(min_length=1)
    analysis_questions: list[str] = Field(min_length=1)
    assumptions: list[str] = Field(default_factory=list)


class SelectDatasetPayload(BaseModel):
    """Structured output schema for selecting a dataset candidate."""

    model_config = ConfigDict(extra="ignore")

    url: str = Field(min_length=1)
    reason: str = ""


@dataclass
class ExecutionRecord:
    """Captured record of a single sandboxed Python execution."""

    id: str
    purpose: str
    code: str
    ok: bool
    stdout: str
    files: list[str]


@dataclass
class RunState:
    """Mutable state carried across steps during a single agent run."""

    goal: str
    plan: Plan
    initial_plan: Plan
    topic: str = ""
    search_queries: list[str] = field(default_factory=list)
    analysis_questions: list[str] = field(default_factory=list)
    candidates: list[DatasetCandidate] = field(default_factory=list)
    selected: DatasetCandidate | None = None
    select_reason: str = ""
    rejected_urls: list[str] = field(default_factory=list)
    rejected_reasons: dict[str, str] = field(default_factory=dict)
    raw_path: str | None = None
    raw_encoding: str = "utf-8"
    raw_delimiter: str | None = ","
    clean_path: str | None = None
    profile_raw: dict[str, Any] | None = None
    profile_clean: dict[str, Any] | None = None
    executions: dict[str, ExecutionRecord] = field(default_factory=dict)
    insights: list[Insight] = field(default_factory=list)
    recoveries: list[RecoveryRecord] = field(default_factory=list)
    cleaning_log: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    charts: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    recent_events: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    replans: int = 0
    status: RunStatus = RunStatus.COMPLETED
