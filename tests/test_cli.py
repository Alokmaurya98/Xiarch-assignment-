"""Tests for agent.cli commands (run, replay, exit codes) using CliRunner and FakeLLM."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from agent import cli
from agent.llm import FakeLLM
from agent.schemas import EventType, RunStatus
from agent.tracing import Tracer

_RUNNER = CliRunner()


def _valid_plan_json(goal: str) -> str:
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


@respx.mock
def test_cli_run_and_replay_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    csv_lines = ["Entity,Code,Year,Life expectancy"] + [
        f"Country{i},C{i:02d},{2000 + (i % 20)},{60.0 + (i % 20)}" for i in range(40)
    ]
    csv_body = "\n".join(csv_lines) + "\n"

    respx.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    respx.get(
        "https://ourworldindata.org/grapher/life-expectancy.csv?v=1&csvType=full&useColumnShortNames=false"
    ).mock(return_value=httpx.Response(200, content=csv_body.encode("utf-8")))

    owid_url = "https://ourworldindata.org/grapher/life-expectancy.csv?v=1&csvType=full&useColumnShortNames=false"
    fake_llm = FakeLLM(
        [
            _valid_plan_json("Life expectancy trends"),
            json.dumps(
                {
                    "topic": "life expectancy",
                    "search_queries": ["life expectancy"],
                    "analysis_questions": ["What is the mean life expectancy?"],
                    "assumptions": [],
                }
            ),
            json.dumps({"url": owid_url, "reason": "Clean OWID CSV"}),
            (
                "```python\nimport pandas as pd\n"
                "df = pd.read_csv('data/raw.csv')\n"
                "df.to_csv('data/clean.csv', index=False)\n"
                "print('CLEAN: final_shape=' + str(df.shape))\n```"
            ),
            (
                "```python\nimport pandas as pd\n"
                "df = pd.read_csv('data/clean.csv')\n"
                "mean_val = round(float(df['Life expectancy'].mean()), 2)\n"
                "print(f'RESULT mean_life_expectancy={mean_val}')\n```"
            ),
            (
                "```python\nimport pandas as pd, matplotlib.pyplot as plt\n"
                "df = pd.read_csv('data/clean.csv')\n"
                "plt.figure()\nplt.plot(df['Year'], df['Life expectancy'], '.')\n"
                "plt.title('Life Expectancy')\nplt.xlabel('Year')\nplt.ylabel('Years')\n"
                "plt.savefig('charts/le.png')\n"
                "print('CHART: charts/le.png | trend')\n```"
            ),
            json.dumps(
                [
                    {
                        "id": "I1",
                        "claim": "Mean life expectancy was 69.5 years.",
                        "value": 69.5,
                        "unit": "years",
                        "evidence_id": "E2",
                        "chart": "charts/le.png",
                        "caveats": [],
                    }
                ]
            ),
        ]
    )
    monkeypatch.setattr(cli, "_TEST_LLM_OVERRIDE", fake_llm)

    res = _RUNNER.invoke(cli.app, ["run", "Life expectancy trends", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "completed" in res.output.lower()

    run_dirs = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert len(run_dirs) == 1

    replay = _RUNNER.invoke(cli.app, ["replay", str(run_dirs[0])])
    assert replay.exit_code == 0, replay.output
    assert "Life expectancy trends" in replay.output


def test_cli_exit_codes_for_failed_and_replay_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_llm = FakeLLM(["not json", "still not json"])
    monkeypatch.setattr(cli, "_TEST_LLM_OVERRIDE", bad_llm)

    res = _RUNNER.invoke(cli.app, ["run", "Test fail", "--out", str(tmp_path)])
    assert res.exit_code == 2

    missing = _RUNNER.invoke(cli.app, ["replay", str(tmp_path / "missing_dir")])
    assert missing.exit_code == 2


def test_cli_replay_renders_chaos_trace(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    tracer.emit(EventType.RUN_STARTED, goal="CO2")
    tracer.emit(EventType.CHAOS_INJECTED, scenario="dead_link", detail="404")
    tracer.emit(EventType.RUN_FINISHED, status=RunStatus.PARTIAL.value)
    tracer.close()

    res = _RUNNER.invoke(cli.app, ["replay", str(tracer.run_dir)])
    assert res.exit_code == 0
    assert "CHAOS_INJECTED" in res.output
