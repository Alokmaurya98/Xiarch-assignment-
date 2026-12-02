"""Typer CLI entrypoint for running analyses, replaying traces, and launching the Web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel

from agent.app import execute_run
from agent.chaos import ChaosScenario
from agent.config import Settings
from agent.llm import LLMClient
from agent.render import render_event
from agent.schemas import Report, RunStatus, TraceEvent

app = typer.Typer(
    name="analyst",
    help="Autonomous data analyst agent CLI.",
    no_args_is_help=True,
)

# Optional test hook allowing CLI tests to inject FakeLLM without touching the network.
_TEST_LLM_OVERRIDE: LLMClient | None = None


def _parse_chaos(raw: str | None) -> set[ChaosScenario]:
    if not raw:
        return set()
    scenarios: set[ChaosScenario] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            scenarios.add(ChaosScenario(cleaned))
        except ValueError as exc:
            valid = ", ".join(s.value for s in ChaosScenario)
            raise typer.BadParameter(
                f"Unknown chaos scenario {cleaned!r}. Valid options: {valid}"
            ) from exc
    return scenarios


@app.command("run")
def run_cmd(
    goal: Annotated[str, typer.Argument(help="High-level data analysis goal.")],
    chaos: Annotated[
        str | None,
        typer.Option("--chaos", help="Comma-separated chaos scenarios to inject."),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option("--model", help="Override configured LLM model name."),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Output runs directory (default from AGENT_RUNS_DIR)."),
    ] = None,
) -> None:
    """Run the autonomous data analyst end-to-end on a goal."""
    load_dotenv()
    settings = Settings.from_env()
    updates: dict[str, object] = {}
    if model:
        updates["llm_model"] = model
    if out is not None:
        updates["runs_dir"] = out
    if updates:
        settings = settings.model_copy(update=updates)

    scenarios = _parse_chaos(chaos)
    console = Console()
    outcome = execute_run(
        goal,
        chaos=scenarios,
        settings=settings,
        llm=_TEST_LLM_OVERRIDE,
        console=console,
    )

    console.print(
        Panel(
            f"Run ID: [bold]{outcome.run_id}[/bold]\n"
            f"Status: [bold]{outcome.status.value}[/bold]\n"
            f"Insights: {len(outcome.report.insights)}\n"
            f"Report: {outcome.report_paths['md']}",
            title="Run Summary",
            border_style="green" if outcome.status == RunStatus.COMPLETED else "yellow",
        )
    )

    if outcome.status == RunStatus.COMPLETED:
        raise typer.Exit(code=0)
    if outcome.status == RunStatus.PARTIAL:
        raise typer.Exit(code=1)
    raise typer.Exit(code=2)


@app.command("replay")
def replay_cmd(
    run_dir: Annotated[Path, typer.Argument(help="Path to a past run directory (runs/<run_id>).")],
) -> None:
    """Replay a recorded run trace from trace.jsonl with no LLM or network calls."""
    trace_path = run_dir / "trace.jsonl"
    if not trace_path.exists():
        typer.echo(f"Trace file not found: {trace_path}", err=True)
        raise typer.Exit(code=2)

    console = Console()
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ev = TraceEvent.model_validate_json(line)
        render_event(ev, console)

    report_path = run_dir / "report.json"
    if report_path.exists():
        rep = Report.model_validate_json(report_path.read_text(encoding="utf-8"))
        console.print(
            Panel(
                f"Goal: {rep.goal}\nStatus: {rep.status.value}\nInsights: {len(rep.insights)}",
                title="Recorded Report",
                border_style="cyan",
            )
        )


@app.command("ui")
def ui_cmd(
    port: Annotated[int, typer.Option("--port", help="Port to bind the local Web UI.")] = 8000,
) -> None:
    """Start the local FastAPI + vanilla JS web interface."""
    import uvicorn

    load_dotenv()
    uvicorn.run("agent.web.server:app", host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    app()
