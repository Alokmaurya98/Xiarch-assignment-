"""Evaluation harness computing grounding pass rate, recoveries, cost, and latency."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import respx
import yaml
from dotenv import load_dotenv

from agent.app import execute_run
from agent.chaos import ChaosScenario
from agent.config import Settings
from agent.llm import LLMResponse, Message
from agent.schemas import EventType, Report, RunStatus, TraceEvent


@dataclass(frozen=True)
class EvalMetrics:
    """Per-goal metrics extracted solely from trace.jsonl and report.json."""

    goal_id: str
    status: str
    completed: bool
    schema_valid: bool
    grounding_pass_rate: str
    recoveries: int
    code_repairs: int
    llm_calls: int
    tokens: int
    cost_usd: float
    wall_s: float


def compute_metrics_from_run(goal_id: str, run_dir: Path) -> EvalMetrics:
    """Compute evaluation metrics from saved trace.jsonl and report.json."""
    trace_path = run_dir / "trace.jsonl"
    report_path = run_dir / "report.json"

    events: list[TraceEvent] = []
    if trace_path.exists():
        for line in trace_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(TraceEvent.model_validate_json(line))

    schema_valid = False
    report: Report | None = None
    if report_path.exists():
        try:
            report = Report.model_validate_json(report_path.read_text(encoding="utf-8"))
            schema_valid = True
        except Exception:
            schema_valid = False

    proposed = 0
    grounded = 0
    for ev in events:
        if ev.type == EventType.VERIFIER_DECISION and ev.data.get("check") == "grounding":
            reasons = ev.data.get("reasons") or []
            if reasons and "/" in str(reasons[0]):
                part = str(reasons[0]).split()[0]
                g_str, p_str = part.split("/", 1)
                grounded = int(g_str)
                proposed = int(p_str)

    if proposed == 0 and report is not None and report.insights:
        proposed = len(report.insights)
        grounded = sum(1 for i in report.insights if i.grounded)

    if proposed:
        rate_str = f"{grounded}/{proposed} ({(grounded / proposed * 100):.0f}%)"
    else:
        rate_str = "0/0 (N/A)"
    code_repairs = sum(
        1
        for ev in events
        if ev.type == EventType.RECOVERY_STARTED and ev.data.get("strategy") == "code_repair"
    )

    if report is not None:
        return EvalMetrics(
            goal_id=goal_id,
            status=report.status.value,
            completed=report.status == RunStatus.COMPLETED,
            schema_valid=schema_valid,
            grounding_pass_rate=rate_str,
            recoveries=len(report.recoveries),
            code_repairs=code_repairs,
            llm_calls=report.usage.llm_calls,
            tokens=report.usage.input_tokens + report.usage.output_tokens,
            cost_usd=report.usage.estimated_cost_usd,
            wall_s=report.duration_s,
        )

    return EvalMetrics(
        goal_id=goal_id,
        status="failed",
        completed=False,
        schema_valid=False,
        grounding_pass_rate=rate_str,
        recoveries=0,
        code_repairs=code_repairs,
        llm_calls=0,
        tokens=0,
        cost_usd=0.0,
        wall_s=0.0,
    )


def render_results_markdown(metrics: list[EvalMetrics], *, mode: str) -> str:
    """Format evaluation metrics into evals/results.md."""
    lines = [
        "# Evaluation Results",
        "",
        f"Mode: `{mode}`",
        "",
        "| Goal ID | Status | Completed | Schema Valid | Grounding Pass Rate "
        "| Recoveries | Code Repairs | LLM Calls | Tokens | Est. Cost | Wall (s) |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m in metrics:
        lines.append(
            f"| `{m.goal_id}` | `{m.status}` | {'Y' if m.completed else 'N'} | "
            f"{'Y' if m.schema_valid else 'N'} | {m.grounding_pass_rate} | {m.recoveries} | "
            f"{m.code_repairs} | {m.llm_calls} | {m.tokens} | ${m.cost_usd:.4f} | {m.wall_s:.2f} |"
        )
    lines.append("")
    return "\n".join(lines)


class _OfflineEvalLLM:
    """Deterministic LLM script for offline 8-goal harness verification."""

    def __init__(self, goal_id: str) -> None:
        self.goal_id = goal_id
        self.calls: list[dict[str, Any]] = []

    def complete(
        self, *, system: str, messages: list[Message], max_tokens: int = 4096
    ) -> LLMResponse:
        self.calls.append({"system": system, "messages": messages})
        prompt = messages[-1]["content"]

        if "Produce the JSON execution plan." in prompt:
            goal = prompt.split("User goal:", 1)[1].splitlines()[0].strip()
            assumptions = (
                ["Goal is vague; defaulting to global CO2 emissions trends 2000-2023."]
                if "analyze some data" in goal.lower()
                else []
            )
            plan = {
                "goal": goal,
                "assumptions": assumptions,
                "rationale": "Standard 13-step data analysis pipeline.",
                "steps": [
                    {
                        "id": "S1",
                        "title": "Interpret goal",
                        "kind": "llm",
                        "args_hint": {"task": "interpret"},
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S2",
                        "title": "Search datasets",
                        "kind": "tool",
                        "tool": "dataset_search",
                        "depends_on": ["S1"],
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S3",
                        "title": "Select dataset",
                        "kind": "llm",
                        "args_hint": {"task": "select_dataset"},
                        "depends_on": ["S2"],
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S4",
                        "title": "Fetch dataset",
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
                        "title": "Clean data",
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
                        "title": "Analyze data",
                        "kind": "tool",
                        "tool": "python_executor",
                        "depends_on": ["S8"],
                        "args_hint": {"purpose": "analyze"},
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S10",
                        "title": "Plot charts",
                        "kind": "tool",
                        "tool": "python_executor",
                        "depends_on": ["S9"],
                        "args_hint": {"purpose": "chart"},
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S11",
                        "title": "Extract insights",
                        "kind": "llm",
                        "args_hint": {"task": "insights"},
                        "depends_on": ["S10"],
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S12",
                        "title": "Ground insights",
                        "kind": "verify",
                        "depends_on": ["S11"],
                        "args_hint": {"check": "grounding"},
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S13",
                        "title": "Write report",
                        "kind": "report",
                        "depends_on": ["S12"],
                        "success_criteria": "ok",
                    },
                ],
            }
            return LLMResponse(text=json.dumps(plan), input_tokens=400, output_tokens=320)

        if "The run hit a problem the executor could not fix locally." in prompt:
            revised = {
                "goal": "niche",
                "rationale": "Retry search with broader trade keywords.",
                "steps": [
                    {
                        "id": "S1",
                        "title": "Interpret goal",
                        "kind": "llm",
                        "args_hint": {"task": "interpret"},
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S2",
                        "title": "Search broader historical trade",
                        "kind": "tool",
                        "tool": "dataset_search",
                        "depends_on": ["S1"],
                        "success_criteria": "ok",
                    },
                    {
                        "id": "S3",
                        "title": "Write report",
                        "kind": "report",
                        "depends_on": ["S2"],
                        "success_criteria": "ok",
                    },
                ],
            }
            return LLMResponse(text=json.dumps(revised), input_tokens=280, output_tokens=160)

        if "search_queries" in prompt:
            q_map = {
                "co2_trends": "co2 emissions",
                "life_vs_gdp": "life expectancy gdp",
                "population_growth": "population growth",
                "co2_per_capita": "co2 emissions",
                "niche_unfindable": "baltic amber guild 1310",
                "vague_goal": "co2 emissions",
                "chaos_dead_link": "co2 emissions",
                "chaos_code_bug": "life expectancy",
            }
            q = q_map.get(self.goal_id, "co2 emissions")
            out = {
                "topic": q,
                "search_queries": [q],
                "analysis_questions": ["What is the mean value?", "What is the max value?"],
                "assumptions": [
                    "Evaluated in offline mode against deterministic dataset fixtures."
                ],
            }
            return LLMResponse(text=json.dumps(out), input_tokens=110, output_tokens=80)

        if "Choose the single best candidate" in prompt:
            m = re.search(r"Candidates \(JSON\): (\[.*?\])\n", prompt)
            cands = json.loads(m.group(1)) if m else []
            chosen = next((c for c in cands if c.get("source") == "owid"), cands[0])
            return LLMResponse(
                text=json.dumps({"url": chosen["url"], "reason": "Tabular OWID CSV"}),
                input_tokens=220,
                output_tokens=50,
            )

        if "Write a Python script that cleans the dataset." in prompt:
            code = (
                "import pandas as pd\n"
                "df = pd.read_csv('data/raw.csv')\n"
                "print(f'CLEAN: raw_rows={len(df)}')\n"
                "df = df.dropna().drop_duplicates()\n"
                "df.to_csv('data/clean.csv', index=False)\n"
                "print(f'CLEAN: final_shape={df.shape}')\n"
            )
            return LLMResponse(text=f"```python\n{code}```", input_tokens=300, output_tokens=120)

        if "The script below failed. Fix it." in prompt:
            m = re.search(r"Code:\n(.*?)\nError kind:", prompt, re.DOTALL)
            orig = m.group(1) if m else ""
            fixed = "\n".join(
                ln
                for ln in orig.splitlines()
                if "__chaos_nonexistent_column__" not in ln and "CHAOS_INJECTED" not in ln
            )
            return LLMResponse(text=f"```python\n{fixed}\n```", input_tokens=260, output_tokens=120)

        if "Write a Python script that answers these questions" in prompt:
            code = (
                "import pandas as pd\n"
                "df = pd.read_csv('data/clean.csv')\n"
                "mean_v = round(float(df['Value'].mean()), 2)\n"
                "max_v = round(float(df['Value'].max()), 2)\n"
                "min_v = round(float(df['Value'].min()), 2)\n"
                "print(f'RESULT mean_val={mean_v}')\n"
                "print(f'RESULT max_val={max_v}')\n"
                "print(f'RESULT min_val={min_v}')\n"
            )
            return LLMResponse(text=f"```python\n{code}```", input_tokens=280, output_tokens=130)

        if "Write a Python script that creates 2 to 4 charts" in prompt:
            code = (
                "import pandas as pd, matplotlib.pyplot as plt\n"
                "df = pd.read_csv('data/clean.csv')\n"
                "for idx, title in enumerate(['Trend', 'Distribution', 'Comparison'], 1):\n"
                "    plt.figure()\n"
                "    plt.plot(df['Year'], df['Value'])\n"
                "    plt.title(title)\n"
                "    plt.savefig(f'charts/c{idx}.png')\n"
                "    print(f'CHART: charts/c{idx}.png | {title}')\n"
            )
            return LLMResponse(text=f"```python\n{code}```", input_tokens=240, output_tokens=140)

        if "Below are RESULT lines printed by analysis code" in prompt:
            lines = re.findall(r"\[(E\d+)\] RESULT ([a-z0-9_]+)=(.+)", prompt)
            by_key = {k: (eid, v.strip()) for eid, k, v in lines}
            insights = [
                {
                    "id": "I1",
                    "claim": f"Mean value across observations was {by_key['mean_val'][1]}.",
                    "value": float(by_key["mean_val"][1]),
                    "evidence_id": by_key["mean_val"][0],
                    "chart": "charts/c1.png",
                    "caveats": [],
                },
                {
                    "id": "I2",
                    "claim": f"Peak observed value reached {by_key['max_val'][1]}.",
                    "value": float(by_key["max_val"][1]),
                    "evidence_id": by_key["max_val"][0],
                    "chart": "charts/c2.png",
                    "caveats": [],
                },
                {
                    "id": "I3",
                    "claim": f"Minimum observed value was {by_key['min_val'][1]}.",
                    "value": float(by_key["min_val"][1]),
                    "evidence_id": by_key["min_val"][0],
                    "chart": "charts/c3.png",
                    "caveats": [],
                },
            ]
            return LLMResponse(text=json.dumps(insights), input_tokens=250, output_tokens=180)

        raise ValueError(f"Unhandled prompt in offline eval: {prompt[:80]}")


def run_offline_suite(goals: list[dict[str, Any]], runs_dir: Path) -> list[EvalMetrics]:
    """Execute all goals.yaml scenarios offline using respx + real sandbox execution."""
    if runs_dir.exists():
        shutil.rmtree(runs_dir)

    csv_rows = ["Entity,Code,Year,Value"] + [
        f"Country{i},C{i:02d},{2000 + (i % 20)},{round(10.0 + i * 1.5, 2)}" for i in range(40)
    ]
    csv_bytes = ("\n".join(csv_rows) + "\n").encode("utf-8")

    metrics: list[EvalMetrics] = []
    with respx.mock(assert_all_mocked=False) as mock_http:
        mock_http.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
            return_value=httpx.Response(200, json={"results": []})
        )
        mock_http.get(re.compile(r"https://ourworldindata\.org/grapher/.*")).mock(
            return_value=httpx.Response(
                200, content=csv_bytes, headers={"content-type": "text/csv"}
            )
        )

        settings = Settings(runs_dir=runs_dir, max_replans=1)
        for entry in goals:
            gid = str(entry["id"])
            goal = str(entry["goal"])
            chaos = {ChaosScenario(c) for c in entry.get("chaos", [])}
            outcome = execute_run(goal, chaos=chaos, settings=settings, llm=_OfflineEvalLLM(gid))
            metrics.append(compute_metrics_from_run(gid, outcome.run_dir))
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="Run evaluation suite from evals/goals.yaml")
    parser.add_argument("--goals", type=Path, default=Path("evals/goals.yaml"))
    parser.add_argument("--out", type=Path, default=Path("evals/results.md"))
    parser.add_argument("--runs-dir", type=Path, default=Path("runs/evals"))
    parser.add_argument(
        "--from-examples",
        action="store_true",
        help="Summarize existing runs in examples/ instead of executing new runs.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run all 8 goals in evals/goals.yaml offline with scripted LLM + real sandbox.",
    )
    args = parser.parse_args()

    load_dotenv()
    goals: list[dict[str, Any]] = yaml.safe_load(args.goals.read_text(encoding="utf-8"))

    if args.from_examples:
        example_dirs = sorted(p for p in Path("examples").iterdir() if p.is_dir())
        metrics = [compute_metrics_from_run(p.name, p) for p in example_dirs]
        args.out.write_text(
            render_results_markdown(metrics, mode="examples-replay"), encoding="utf-8"
        )
        return

    if args.offline:
        metrics = run_offline_suite(goals, args.runs_dir)
        args.out.write_text(
            render_results_markdown(metrics, mode="offline-8-goals"), encoding="utf-8"
        )
        print(json.dumps([m.__dict__ for m in metrics], indent=2))
        return

    settings = Settings.from_env().model_copy(update={"runs_dir": args.runs_dir})
    metrics = []
    for entry in goals:
        gid = str(entry["id"])
        goal = str(entry["goal"])
        chaos = {ChaosScenario(c) for c in entry.get("chaos", [])}
        outcome = execute_run(goal, chaos=chaos, settings=settings)
        metrics.append(compute_metrics_from_run(gid, outcome.run_dir))

    args.out.write_text(render_results_markdown(metrics, mode="live"), encoding="utf-8")
    print(json.dumps([m.__dict__ for m in metrics], indent=2))


if __name__ == "__main__":
    main()
