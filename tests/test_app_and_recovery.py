"""Tests for app runner edge cases, PLAN_CREATED/REVISED payloads, parse recovery, and chaos E2E."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from agent.app import execute_run
from agent.chaos import ChaosScenario
from agent.config import Settings
from agent.errors import ErrorKind, ParseError
from agent.llm import FakeLLM
from agent.schemas import EventType, RunStatus, ToolName, TraceEvent
from agent.tools.base import Tool, ToolContext
from agent.tools.data_profiler import DataProfilerTool
from agent.tools.python_executor import PythonExecutorTool
from agent.tools.registry import ToolRegistry


def _plan_json(goal: str) -> str:
    return json.dumps(
        {
            "goal": goal,
            "assumptions": [],
            "rationale": "Standard pipeline",
            "steps": [
                {
                    "id": "S1",
                    "title": "Interpret",
                    "kind": "llm",
                    "args_hint": {"task": "interpret"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S2",
                    "title": "Search",
                    "kind": "tool",
                    "tool": "dataset_search",
                    "depends_on": ["S1"],
                    "success_criteria": "ok",
                },
                {
                    "id": "S3",
                    "title": "Select",
                    "kind": "llm",
                    "args_hint": {"task": "select_dataset"},
                    "depends_on": ["S2"],
                    "success_criteria": "ok",
                },
                {
                    "id": "S4",
                    "title": "Fetch",
                    "kind": "tool",
                    "tool": "dataset_fetch",
                    "depends_on": ["S3"],
                    "success_criteria": "ok",
                },
                {
                    "id": "S5",
                    "title": "Profile raw",
                    "kind": "tool",
                    "tool": "data_profiler",
                    "depends_on": ["S4"],
                    "success_criteria": "ok",
                },
                {
                    "id": "S6",
                    "title": "Clean",
                    "kind": "tool",
                    "tool": "python_executor",
                    "depends_on": ["S5"],
                    "args_hint": {"purpose": "clean"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S7",
                    "title": "Profile clean",
                    "kind": "tool",
                    "tool": "data_profiler",
                    "depends_on": ["S6"],
                    "args_hint": {"target": "clean"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S8",
                    "title": "Quality gate",
                    "kind": "verify",
                    "depends_on": ["S7"],
                    "args_hint": {"check": "quality_gate"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S9",
                    "title": "Analyze",
                    "kind": "tool",
                    "tool": "python_executor",
                    "depends_on": ["S8"],
                    "args_hint": {"purpose": "analyze"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S10",
                    "title": "Chart",
                    "kind": "tool",
                    "tool": "python_executor",
                    "depends_on": ["S9"],
                    "args_hint": {"purpose": "chart"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S11",
                    "title": "Insights",
                    "kind": "llm",
                    "args_hint": {"task": "insights"},
                    "depends_on": ["S10"],
                    "success_criteria": "ok",
                },
                {
                    "id": "S12",
                    "title": "Ground",
                    "kind": "verify",
                    "depends_on": ["S11"],
                    "args_hint": {"check": "grounding"},
                    "success_criteria": "ok",
                },
                {
                    "id": "S13",
                    "title": "Report",
                    "kind": "report",
                    "depends_on": ["S12"],
                    "success_criteria": "ok",
                },
            ],
        }
    )


class _SearchArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    query: str


class _StubSearchTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATASET_SEARCH
    description: ClassVar[str] = "Stub search"
    args_model: ClassVar[type[BaseModel]] = _SearchArgs

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        return {
            "candidates": [
                {
                    "source": "owid",
                    "title": "Dataset A",
                    "url": "https://example.test/a.csv",
                    "format": "csv",
                    "score": 10.0,
                },
                {
                    "source": "owid",
                    "title": "Dataset B",
                    "url": "https://example.test/b.csv",
                    "format": "csv",
                    "score": 8.0,
                },
            ],
            "queries_tried": ["q"],
            "source_errors": {},
        }


class _FetchArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    url: str
    source: str
    format_hint: str | None = None


class _StubFetchTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATASET_FETCH
    description: ClassVar[str] = "Stub fetch"
    args_model: ClassVar[type[BaseModel]] = _FetchArgs

    def __init__(self, *, malformed_first: bool = False) -> None:
        self.calls = 0
        self.malformed_first = malformed_first

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        self.calls += 1
        data_dir = ctx.run_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "raw.csv"
        if self.malformed_first and self.calls == 1:
            path.write_text("corrupt_blob_no_csv", encoding="utf-8")
        else:
            rows = ["Entity,Code,Year,Value"] + [
                f"Country{i},C{i:02d},{2000 + (i % 10)},{10.0 + i}" for i in range(40)
            ]
            path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return {
            "path": "data/raw.csv",
            "bytes": path.stat().st_size,
            "format": "csv",
            "encoding": "utf-8",
            "delimiter": ",",
            "sha256": "abc",
            "rows_estimate": 40,
        }


class _FailOnceProfilerTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATA_PROFILER
    description: ClassVar[str] = "Profiler that raises ParseError once"
    args_model: ClassVar[type[BaseModel]] = DataProfilerTool.args_model

    def __init__(self) -> None:
        self._real = DataProfilerTool()
        self._failed_once = False

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        if not self._failed_once:
            self._failed_once = True
            raise ParseError("Could not parse raw CSV delimiter.")
        return self._real.run(args, ctx)


def test_execute_run_planning_failure_emits_honest_failed_report(tmp_path: Path) -> None:
    bad_llm = FakeLLM(["invalid json", "still invalid"])
    outcome = execute_run(
        "Test planning failure",
        settings=Settings(runs_dir=tmp_path),
        llm=bad_llm,
    )
    assert outcome.status == RunStatus.FAILED
    assert outcome.report.limitations
    events = [
        TraceEvent.model_validate_json(ln)
        for ln in (outcome.run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    types = [e.type for e in events]
    assert types[0] == EventType.RUN_STARTED
    assert EventType.ERROR_DETECTED in types
    assert EventType.REPORT_READY in types
    assert types[-1] == EventType.RUN_FINISHED


def test_bad_encoding_chaos_e2e_triggers_repair_and_completes(tmp_path: Path) -> None:
    reg = ToolRegistry()
    reg.register(_StubSearchTool())
    reg.register(_StubFetchTool())
    reg.register(DataProfilerTool())
    reg.register(PythonExecutorTool())

    clean_utf8_fails = (
        "```python\n"
        "import pandas as pd\n"
        "df = pd.read_csv('data/raw.csv', encoding='utf-8')\n"
        "df.to_csv('data/clean.csv', index=False)\n"
        "print('CLEAN: final_shape=' + str(df.shape))\n"
        "```"
    )
    clean_latin1_ok = (
        "```python\n"
        "import pandas as pd\n"
        "df = pd.read_csv('data/raw.csv', encoding='latin-1')\n"
        "df.to_csv('data/clean.csv', index=False)\n"
        "print('CLEAN: final_shape=' + str(df.shape))\n"
        "```"
    )
    analyze_code = (
        "```python\n"
        "import pandas as pd\n"
        "df = pd.read_csv('data/clean.csv')\n"
        "print('RESULT mean_val=' + str(round(float(df.iloc[:, -1].mean()), 2)))\n"
        "```"
    )
    chart_code = (
        "```python\n"
        "import matplotlib.pyplot as plt\n"
        "plt.figure()\nplt.plot([1, 2], [10, 20])\n"
        "plt.title('Trend')\nplt.savefig('charts/t.png')\n"
        "print('CHART: charts/t.png | trend')\n"
        "```"
    )
    llm = FakeLLM(
        [
            _plan_json("Encoding test"),
            json.dumps(
                {
                    "topic": "test",
                    "search_queries": ["test"],
                    "analysis_questions": ["What is mean?"],
                    "assumptions": [],
                }
            ),
            json.dumps({"url": "https://example.test/a.csv", "reason": "best"}),
            clean_utf8_fails,
            clean_latin1_ok,
            analyze_code,
            chart_code,
            json.dumps(
                [
                    {
                        "id": "I1",
                        "claim": "Mean value was 29.5.",
                        "value": 29.5,
                        "evidence_id": "E3",
                        "chart": "charts/t.png",
                        "caveats": [],
                    }
                ]
            ),
        ]
    )
    outcome = execute_run(
        "Encoding test",
        chaos={ChaosScenario.BAD_ENCODING},
        settings=Settings(runs_dir=tmp_path),
        llm=llm,
        registry=reg,
    )
    assert outcome.status == RunStatus.COMPLETED
    assert any(
        r.error_kind == ErrorKind.CODE_ERROR and r.succeeded for r in outcome.report.recoveries
    )
    events = [
        TraceEvent.model_validate_json(ln)
        for ln in (outcome.run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    plan_ev = next(e for e in events if e.type == EventType.PLAN_CREATED)
    assert "plan" in plan_ev.data and len(plan_ev.data["plan"]["steps"]) == 13


def test_poisoned_data_and_parse_recovery(tmp_path: Path) -> None:
    # 1. Poisoned data triggers dataset_usable failure -> fallback to Dataset B
    reg1 = ToolRegistry()
    reg1.register(_StubSearchTool())
    reg1.register(_StubFetchTool())
    reg1.register(DataProfilerTool())
    reg1.register(PythonExecutorTool())

    llm1 = FakeLLM(
        [
            _plan_json("Poisoned test"),
            json.dumps(
                {
                    "topic": "t",
                    "search_queries": ["t"],
                    "analysis_questions": ["mean?"],
                    "assumptions": [],
                }
            ),
            json.dumps({"url": "https://example.test/a.csv", "reason": "first"}),
            json.dumps({"url": "https://example.test/b.csv", "reason": "fallback"}),
            (
                "```python\nimport pandas as pd\ndf = pd.read_csv('data/raw.csv')\n"
                "df.to_csv('data/clean.csv', index=False)\nprint('CLEAN: ok')\n```"
            ),
            (
                "```python\nimport pandas as pd\ndf = pd.read_csv('data/clean.csv')\n"
                "print('RESULT mean_val=' + str(round(float(df['Value'].mean()), 2)))\n```"
            ),
            (
                "```python\nimport matplotlib.pyplot as plt\nplt.figure()\n"
                "plt.plot([1, 2], [1, 2])\nplt.savefig('charts/c.png')\n```"
            ),
            json.dumps(
                [
                    {
                        "id": "I1",
                        "claim": "Mean value was 29.5.",
                        "value": 29.5,
                        "evidence_id": "E2",
                        "chart": "charts/c.png",
                        "caveats": [],
                    }
                ]
            ),
        ]
    )
    out1 = execute_run(
        "Poisoned test",
        chaos={ChaosScenario.POISONED_DATA},
        settings=Settings(runs_dir=tmp_path / "p"),
        llm=llm1,
        registry=reg1,
    )
    assert out1.status == RunStatus.COMPLETED
    assert any(
        r.error_kind == ErrorKind.DATA_QUALITY and r.succeeded for r in out1.report.recoveries
    )

    # 2. ParseError on data_profiler triggers LLM parser recovery before dataset fallback
    reg2 = ToolRegistry()
    reg2.register(_StubSearchTool())
    reg2.register(_StubFetchTool(malformed_first=True))
    reg2.register(_FailOnceProfilerTool())
    reg2.register(PythonExecutorTool())

    parser_fix = (
        "```python\n"
        "rows = ['Entity,Code,Year,Value'] + [\n"
        "    f'Country{i},C{i:02d},{2000+(i%10)},{10.0+i}' for i in range(40)\n"
        "]\n"
        "with open('data/raw.csv', 'w', encoding='utf-8') as f:\n"
        "    f.write('\\n'.join(rows) + '\\n')\n"
        "print('CLEAN: normalized')\n"
        "```"
    )
    llm2 = FakeLLM(
        [
            _plan_json("Parse test"),
            json.dumps(
                {
                    "topic": "t",
                    "search_queries": ["t"],
                    "analysis_questions": ["mean?"],
                    "assumptions": [],
                }
            ),
            json.dumps({"url": "https://example.test/a.csv", "reason": "first"}),
            parser_fix,
            (
                "```python\nimport pandas as pd\ndf = pd.read_csv('data/raw.csv')\n"
                "df.to_csv('data/clean.csv', index=False)\nprint('CLEAN: ok')\n```"
            ),
            (
                "```python\nimport pandas as pd\ndf = pd.read_csv('data/clean.csv')\n"
                "print('RESULT mean_val=' + str(round(float(df['Value'].mean()), 2)))\n```"
            ),
            (
                "```python\nimport matplotlib.pyplot as plt\nplt.figure()\n"
                "plt.plot([1, 2], [1, 2])\nplt.savefig('charts/c.png')\n```"
            ),
            json.dumps(
                [
                    {
                        "id": "I1",
                        "claim": "Mean value was 29.5.",
                        "value": 29.5,
                        "evidence_id": "E3",
                        "chart": "charts/c.png",
                        "caveats": [],
                    }
                ]
            ),
        ]
    )
    out2 = execute_run(
        "Parse test",
        settings=Settings(runs_dir=tmp_path / "parse"),
        llm=llm2,
        registry=reg2,
    )
    assert out2.status == RunStatus.COMPLETED
    assert any(
        r.error_kind == ErrorKind.PARSE_ERROR and r.succeeded for r in out2.report.recoveries
    )
