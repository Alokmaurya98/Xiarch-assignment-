"""Tests for agent.executor happy path, code repair, identical code refusal, and budget stop."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from agent.budget import Budget
from agent.config import Settings
from agent.errors import CodeError, TransientError
from agent.executor import Executor
from agent.llm import FakeLLM
from agent.replanner import Replanner
from agent.schemas import (
    Plan,
    RunStatus,
    Step,
    StepKind,
    ToolName,
    TraceEvent,
)
from agent.tools.base import Tool, ToolContext
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer
from agent.verifier import Verifier


class _SearchArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    query: str


class _FakeSearchTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATASET_SEARCH
    description: ClassVar[str] = "Fake search"
    args_model: ClassVar[type[BaseModel]] = _SearchArgs

    def __init__(self, fail_once: bool = False) -> None:
        self.calls = 0
        self.fail_once = fail_once

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        self.calls += 1
        if self.fail_once and self.calls == 1:
            raise TransientError("temporary search 503")
        return {
            "candidates": [
                {
                    "source": "owid",
                    "title": "CO2 Dataset",
                    "url": "https://example.test/co2.csv",
                    "format": "csv",
                    "score": 10.0,
                }
            ],
            "queries_tried": ["co2"],
            "source_errors": {},
        }


class _FetchArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    url: str
    source: str
    format_hint: str | None = None


class _FakeFetchTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATASET_FETCH
    description: ClassVar[str] = "Fake fetch"
    args_model: ClassVar[type[BaseModel]] = _FetchArgs

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        (ctx.run_dir / "data").mkdir(parents=True, exist_ok=True)
        (ctx.run_dir / "data/raw.csv").write_text(
            "country,year,co2\nUSA,2023,5.0\n", encoding="utf-8"
        )
        return {
            "path": "data/raw.csv",
            "bytes": 40,
            "format": "csv",
            "encoding": "utf-8",
            "delimiter": ",",
            "sha256": "abc",
            "rows_estimate": 40,
        }


class _ProfArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    path: str


class _FakeProfilerTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATA_PROFILER
    description: ClassVar[str] = "Fake profiler"
    args_model: ClassVar[type[BaseModel]] = _ProfArgs

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        return {
            "rows": 50,
            "columns": ["country", "year", "co2"],
            "dtypes": {"country": "object", "year": "int64", "co2": "float64"},
            "null_pct": {"country": 0.0, "year": 0.0, "co2": 0.0},
            "duplicate_rows": 0,
            "numeric_stats": {
                "year": {"min": 2000, "max": 2023, "mean": 2011.5, "std": 5.0},
                "co2": {"min": 1.0, "max": 10.0, "mean": 5.0, "std": 2.0},
            },
            "top_values": {},
            "sample": [],
            "year_range": [2000, 2023],
            "quality_flags": [],
        }


class _ExecArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    code: str
    purpose: str


class _ScriptedExecTool(Tool):
    name: ClassVar[ToolName] = ToolName.PYTHON_EXECUTOR
    description: ClassVar[str] = "Scripted python executor"
    args_model: ClassVar[type[BaseModel]] = _ExecArgs

    def __init__(self, fail_purposes: set[str] | None = None, fail_always: bool = False) -> None:
        self.seen_codes: list[str] = []
        self.fail_purposes = fail_purposes or set()
        self.fail_always = fail_always
        self._counter = 0

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, _ExecArgs)
        self.seen_codes.append(args.code)
        self._counter += 1
        eid = f"E{self._counter}"
        if self.fail_always or args.purpose in self.fail_purposes:
            if not self.fail_always:
                self.fail_purposes.discard(args.purpose)
            raise CodeError("KeyError: 'bad_col'", details={"traceback": "KeyError: 'bad_col'"})
        if args.purpose == "clean":
            return {
                "execution_id": eid,
                "stdout": "CLEAN: final_shape=(50, 3)\n",
                "stderr_tail": "",
                "files": ["data/clean.csv"],
                "duration_ms": 5.0,
            }
        if args.purpose == "analyze":
            return {
                "execution_id": eid,
                "stdout": "RESULT global_co2=37.5\n",
                "stderr_tail": "",
                "files": [],
                "duration_ms": 5.0,
            }
        return {
            "execution_id": eid,
            "stdout": "CHART: charts/trend.png | trend\n",
            "stderr_tail": "",
            "files": ["charts/trend.png"],
            "duration_ms": 5.0,
        }


def _standard_plan() -> Plan:
    return Plan(
        goal="CO2 emissions trends",
        steps=[
            Step(
                id="S1",
                title="Interpret goal",
                kind=StepKind.LLM,
                args_hint={"task": "interpret"},
                success_criteria="ok",
            ),
            Step(
                id="S2",
                title="Search datasets",
                kind=StepKind.TOOL,
                tool=ToolName.DATASET_SEARCH,
                depends_on=["S1"],
                success_criteria="ok",
            ),
            Step(
                id="S3",
                title="Select dataset",
                kind=StepKind.LLM,
                args_hint={"task": "select_dataset"},
                depends_on=["S2"],
                success_criteria="ok",
            ),
            Step(
                id="S4",
                title="Fetch dataset",
                kind=StepKind.TOOL,
                tool=ToolName.DATASET_FETCH,
                depends_on=["S3"],
                success_criteria="ok",
            ),
            Step(
                id="S5",
                title="Profile raw",
                kind=StepKind.TOOL,
                tool=ToolName.DATA_PROFILER,
                depends_on=["S4"],
                success_criteria="ok",
            ),
            Step(
                id="S6",
                title="Clean data",
                kind=StepKind.TOOL,
                tool=ToolName.PYTHON_EXECUTOR,
                depends_on=["S5"],
                args_hint={"purpose": "clean"},
                success_criteria="ok",
            ),
            Step(
                id="S7",
                title="Profile clean",
                kind=StepKind.TOOL,
                tool=ToolName.DATA_PROFILER,
                depends_on=["S6"],
                args_hint={"target": "clean"},
                success_criteria="ok",
            ),
            Step(
                id="S8",
                title="Quality gate",
                kind=StepKind.VERIFY,
                depends_on=["S7"],
                args_hint={"check": "quality_gate"},
                success_criteria="ok",
            ),
            Step(
                id="S9",
                title="Analyze",
                kind=StepKind.TOOL,
                tool=ToolName.PYTHON_EXECUTOR,
                depends_on=["S8"],
                args_hint={"purpose": "analyze"},
                success_criteria="ok",
            ),
            Step(
                id="S10",
                title="Chart",
                kind=StepKind.TOOL,
                tool=ToolName.PYTHON_EXECUTOR,
                depends_on=["S9"],
                args_hint={"purpose": "chart"},
                success_criteria="ok",
            ),
            Step(
                id="S11",
                title="Extract insights",
                kind=StepKind.LLM,
                args_hint={"task": "insights"},
                depends_on=["S10"],
                success_criteria="ok",
            ),
            Step(
                id="S12",
                title="Ground insights",
                kind=StepKind.VERIFY,
                depends_on=["S11"],
                args_hint={"check": "grounding"},
                success_criteria="ok",
            ),
            Step(
                id="S13",
                title="Write report",
                kind=StepKind.REPORT,
                depends_on=["S12"],
                success_criteria="ok",
            ),
        ],
    )


def _base_llm_replies(extra_repair: str | None = None) -> list[str]:
    replies = [
        json.dumps(
            {
                "topic": "co2",
                "search_queries": ["co2 emissions"],
                "analysis_questions": ["What is global co2?"],
                "assumptions": [],
            }
        ),
        json.dumps({"url": "https://example.test/co2.csv", "reason": "best"}),
        "```python\nprint('CLEAN: final_shape=(50, 3)')\n```",
        "```python\nprint('RESULT global_co2=37.5')\n```",
    ]
    if extra_repair is not None:
        replies.append(extra_repair)
    replies.extend(
        [
            "```python\nprint('CHART: charts/trend.png | trend')\n```",
            json.dumps(
                [
                    {
                        "id": "I1",
                        "claim": "Global CO2 reached 37.5 Gt.",
                        "value": 37.5,
                        "unit": "Gt",
                        "evidence_id": "E2",
                        "chart": "charts/trend.png",
                        "caveats": [],
                    }
                ]
            ),
        ]
    )
    return replies


def test_executor_happy_path_and_transient_retry(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)
    settings = Settings()
    budget = Budget(settings, tracer=tracer)
    reg = ToolRegistry()
    reg.register(_FakeSearchTool(fail_once=True))
    reg.register(_FakeFetchTool())
    reg.register(_FakeProfilerTool())
    reg.register(_ScriptedExecTool())

    llm = FakeLLM(_base_llm_replies())
    ex = Executor(
        llm=llm,
        registry=reg,
        verifier=Verifier(),
        replanner=Replanner(llm=llm, registry=reg, budget=budget, tracer=tracer, settings=settings),
        tracer=tracer,
        budget=budget,
        settings=settings,
        sleep_fn=lambda _: None,
    )
    state = ex.run(_standard_plan())
    tracer.close()

    assert state.status == RunStatus.COMPLETED
    assert len(state.insights) == 1
    assert state.insights[0].grounded is True
    assert len(state.recoveries) == 1
    assert state.recoveries[0].succeeded is True


def test_executor_code_repair_succeeds(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    settings = Settings(max_code_repairs=2)
    budget = Budget(settings, tracer=tracer)
    reg = ToolRegistry()
    reg.register(_FakeSearchTool())
    reg.register(_FakeFetchTool())
    reg.register(_FakeProfilerTool())
    exec_tool = _ScriptedExecTool(fail_purposes={"analyze"})
    reg.register(exec_tool)

    # Note: E2 failed, so repaired E3 produces E3; insight cites E3!
    replies = [
        json.dumps(
            {
                "topic": "co2",
                "search_queries": ["co2"],
                "analysis_questions": ["q1"],
                "assumptions": [],
            }
        ),
        json.dumps({"url": "https://example.test/co2.csv", "reason": "best"}),
        "```python\nprint('clean')\n```",
        "```python\nprint('broken')\n```",
        "```python\nprint('RESULT global_co2=37.5')\n```",
        "```python\nprint('chart')\n```",
        json.dumps(
            [
                {
                    "id": "I1",
                    "claim": "CO2 was 37.5 Gt.",
                    "value": 37.5,
                    "unit": "Gt",
                    "evidence_id": "E3",
                    "chart": None,
                    "caveats": [],
                }
            ]
        ),
    ]
    llm = FakeLLM(replies)
    ex = Executor(
        llm=llm,
        registry=reg,
        verifier=Verifier(),
        replanner=Replanner(llm=llm, registry=reg, budget=budget, tracer=tracer, settings=settings),
        tracer=tracer,
        budget=budget,
        settings=settings,
        sleep_fn=lambda _: None,
    )
    state = ex.run(_standard_plan())
    tracer.close()

    assert state.status == RunStatus.COMPLETED
    assert len(exec_tool.seen_codes) == 4  # clean + broken analyze + repaired analyze + chart
    assert state.recoveries[0].succeeded is True


def test_executor_refuses_identical_code_resubmission(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    settings = Settings(max_code_repairs=3, max_replans=0)
    budget = Budget(settings, tracer=tracer)
    reg = ToolRegistry()
    reg.register(_FakeSearchTool())
    reg.register(_FakeFetchTool())
    reg.register(_FakeProfilerTool())
    exec_tool = _ScriptedExecTool(fail_always=True)
    reg.register(exec_tool)

    identical = "```python\nprint('broken_same')\n```"
    replies = [
        json.dumps(
            {
                "topic": "co2",
                "search_queries": ["co2"],
                "analysis_questions": ["q1"],
                "assumptions": [],
            }
        ),
        json.dumps({"url": "https://example.test/co2.csv", "reason": "best"}),
        identical,
        identical,  # LLM returns identical code on repair -> must NOT resubmit!
    ]
    llm = FakeLLM(replies)
    ex = Executor(
        llm=llm,
        registry=reg,
        verifier=Verifier(),
        replanner=Replanner(llm=llm, registry=reg, budget=budget, tracer=tracer, settings=settings),
        tracer=tracer,
        budget=budget,
        settings=settings,
        sleep_fn=lambda _: None,
    )
    state = ex.run(_standard_plan())
    tracer.close()

    assert len(exec_tool.seen_codes) == 1
    assert state.status == RunStatus.PARTIAL
    assert any("identical" in r.detail.lower() for r in state.recoveries)


def test_executor_budget_exhaustion_returns_partial(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    settings = Settings(max_steps=3, max_replans=0)
    budget = Budget(settings, tracer=tracer)
    reg = ToolRegistry()
    reg.register(_FakeSearchTool())
    llm = FakeLLM(
        [
            json.dumps(
                {
                    "topic": "co2",
                    "search_queries": ["co2"],
                    "analysis_questions": ["q1"],
                    "assumptions": [],
                }
            ),
            json.dumps({"url": "https://example.test/co2.csv", "reason": "best"}),
        ]
    )
    ex = Executor(
        llm=llm,
        registry=reg,
        verifier=Verifier(),
        replanner=Replanner(llm=llm, registry=reg, budget=budget, tracer=tracer, settings=settings),
        tracer=tracer,
        budget=budget,
        settings=settings,
        sleep_fn=lambda _: None,
    )
    state = ex.run(_standard_plan())
    tracer.close()

    assert state.status in (RunStatus.PARTIAL, RunStatus.FAILED)
    assert any("budget" in lim.lower() for lim in state.limitations)
