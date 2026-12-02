"""Rich CLI rendering for execution plans, plan diffs, and live/replayed trace events."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from agent.schemas import EventType, Plan, StepStatus, TraceEvent

_STATUS_STYLE: dict[StepStatus, str] = {
    StepStatus.PENDING: "dim",
    StepStatus.RUNNING: "cyan",
    StepStatus.DONE: "green",
    StepStatus.FAILED: "red bold",
    StepStatus.SKIPPED: "yellow",
}


def render_plan(plan: Plan, console: Console, *, title: str = "Plan") -> None:
    """Render the execution plan table and assumptions before execution."""
    if plan.assumptions:
        console.print(
            Panel(
                "\n".join(f"• {a}" for a in plan.assumptions),
                title=f"{title} Assumptions (rev {plan.revision})",
                border_style="dim",
            )
        )

    table = Table(title=f"{title} (rev {plan.revision})", show_lines=False)
    table.add_column("ID", style="bold cyan", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Tool", style="magenta", no_wrap=True)
    table.add_column("Title")
    table.add_column("Deps", style="dim")
    table.add_column("Status", no_wrap=True)

    for step in plan.steps:
        style = _STATUS_STYLE.get(step.status, "")
        table.add_row(
            step.id,
            step.kind.value,
            step.tool.value if step.tool else "-",
            step.title,
            ",".join(step.depends_on) or "-",
            f"[{style}]{step.status.value}[/{style}]" if style else step.status.value,
        )
    console.print(table)


def render_plan_diff(old: Plan, new: Plan, console: Console) -> None:
    """Render added, removed, and modified steps between two plan revisions."""
    old_by_id = {s.id: s for s in old.steps}
    new_by_id = {s.id: s for s in new.steps}

    lines: list[str] = []
    for s in new.steps:
        if s.id not in old_by_id:
            lines.append(f"[green]+ {s.id}: {s.title}[/green]")
        else:
            prev = old_by_id[s.id]
            if prev.title != s.title or prev.description != s.description or prev.tool != s.tool:
                lines.append(f"[yellow]~ {s.id}: {prev.title} -> {s.title}[/yellow]")
    for s in old.steps:
        if s.id not in new_by_id:
            lines.append(f"[red]- {s.id}: {s.title}[/red]")

    if not lines:
        lines.append("[dim](no structural step changes)[/dim]")
    console.print(
        Panel(
            "\n".join(lines),
            title=f"Plan Revised (rev {old.revision} -> rev {new.revision})",
            border_style="magenta",
        )
    )


def render_event(ev: TraceEvent, console: Console) -> None:
    """Render a single TraceEvent cleanly for both live CLI output and replay."""
    ts = ev.ts.strftime("%H:%M:%S")
    prefix = f"[dim]{ts} #{ev.seq:03d}[/dim]"
    step_tag = f" [bold]{ev.step_id}[/bold]" if ev.step_id else ""

    if ev.type == EventType.RUN_STARTED:
        console.print(
            Panel(
                f"Goal: {ev.data.get('goal', '')}\nRun ID: {ev.run_id}",
                title="Run Started",
                border_style="cyan",
            )
        )
    elif ev.type == EventType.PLAN_CREATED:
        console.print(f"{prefix} [cyan]PLAN_CREATED[/cyan] steps={ev.data.get('step_count', '?')}")
    elif ev.type == EventType.PLAN_REVISED:
        console.print(
            Panel(
                f"Revision {ev.data.get('revision', '?')}: {ev.data.get('reason', '')}",
                title="Plan Revised",
                border_style="magenta",
            )
        )
    elif ev.type == EventType.STEP_STARTED:
        console.print(f"{prefix}{step_tag} [cyan]STEP_STARTED[/cyan] {ev.data.get('title', '')}")
    elif ev.type == EventType.STEP_FINISHED:
        status = ev.data.get("status", "done")
        summary = ev.data.get("summary", "")
        color = "green" if status == "done" else "yellow"
        console.print(f"{prefix}{step_tag} [{color}]STEP_FINISHED[/{color}] ({status}) {summary}")
    elif ev.type == EventType.TOOL_CALLED:
        console.print(
            f"{prefix}{step_tag} [dim]TOOL_CALLED {ev.data.get('tool')} "
            f"(attempt {ev.data.get('attempt', 1)})[/dim]"
        )
    elif ev.type == EventType.TOOL_RESULT:
        ok = ev.data.get("ok", False)
        dur = ev.data.get("duration_ms", 0.0)
        tag = "[green]ok[/green]" if ok else f"[red]{ev.data.get('error_kind', 'err')}[/red]"
        console.print(f"{prefix}{step_tag} TOOL_RESULT {ev.data.get('tool')} {tag} ({dur:.0f}ms)")
    elif ev.type == EventType.CHAOS_INJECTED:
        console.print(
            Panel(
                f"Scenario: [bold]{ev.data.get('scenario', '')}[/bold]\n"
                f"{ev.data.get('detail', '')}",
                title="CHAOS_INJECTED (Injected Failure)",
                border_style="yellow",
            )
        )
    elif ev.type == EventType.ERROR_DETECTED:
        console.print(
            Panel(
                f"Kind: [bold]{ev.data.get('kind', '')}[/bold]\n"
                f"Message: {ev.data.get('message', '')}\n"
                f"Strategy: {ev.data.get('strategy', '')}",
                title=f"ERROR_DETECTED{step_tag}",
                border_style="red",
            )
        )
    elif ev.type in (EventType.RECOVERY_STARTED, EventType.RECOVERY_RESULT):
        console.print(
            Panel(
                f"Strategy: [bold]{ev.data.get('strategy', '')}[/bold] "
                f"(attempt {ev.data.get('attempt', 1)})\n"
                f"{ev.data.get('detail', ev.data.get('message', ''))}",
                title=f"{ev.type.value}{step_tag}",
                border_style="magenta",
            )
        )
    elif ev.type == EventType.VERIFIER_DECISION:
        ok = ev.data.get("ok", False)
        reasons = ", ".join(ev.data.get("reasons", []))
        console.print(
            f"{prefix}{step_tag} VERIFIER_DECISION ok={ok} "
            f"action={ev.data.get('action', '')} {reasons}"
        )
    elif ev.type == EventType.BUDGET_WARNING:
        console.print(
            Panel(
                f"Resource {ev.data.get('resource')} at {ev.data.get('pct')}% "
                f"({ev.data.get('used')}/{ev.data.get('limit')})",
                title="BUDGET_WARNING",
                border_style="yellow",
            )
        )
    elif ev.type == EventType.REPORT_READY:
        console.print(f"{prefix} [green]REPORT_READY[/green] {ev.data.get('path', '')}")
    elif ev.type == EventType.RUN_FINISHED:
        status = ev.data.get("status", "")
        style = "green" if status == "completed" else "yellow"
        console.print(
            Panel(
                f"Final status: [bold]{status}[/bold]",
                title="Run Finished",
                border_style=style,
            )
        )
    else:
        console.print(f"{prefix}{step_tag} {ev.type.value}")
