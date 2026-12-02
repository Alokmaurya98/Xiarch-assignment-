"""Structured report builder and JSON/Markdown/HTML writer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader

from agent.executor import RunState
from agent.schemas import Plan, Report, RunStatus, UsageSummary


def _compute_plan_diff_lines(initial: Plan | None, final: Plan | None) -> list[str]:
    if initial is None or final is None or initial.revision == final.revision:
        return []
    old_by_id = {s.id: s for s in initial.steps}
    new_by_id = {s.id: s for s in final.steps}
    lines: list[str] = []
    for s in final.steps:
        if s.id not in old_by_id:
            lines.append(f"+ {s.id}: {s.title}")
        else:
            prev = old_by_id[s.id]
            if prev.title != s.title or prev.tool != s.tool:
                lines.append(f"~ {s.id}: {prev.title} -> {s.title}")
    for s in initial.steps:
        if s.id not in new_by_id:
            lines.append(f"- {s.id}: {s.title}")
    return lines


def build_report(
    state: RunState,
    *,
    status: RunStatus,
    usage: UsageSummary,
    duration_s: float,
    limitations: list[str],
    run_id: str = "run",
) -> Report:
    """Build and validate a schema-compliant Report from RunState."""
    prof = state.profile_clean or state.profile_raw or {}
    cols = prof.get("columns", [])
    dataset_info: dict[str, Any] = {}
    if state.selected is not None:
        dataset_info = {
            "source": state.selected.source,
            "title": state.selected.title,
            "url": state.selected.url,
            "license": state.selected.license or "unspecified",
            "rows": prof.get("rows"),
            "columns": len(cols) if isinstance(cols, list) else cols,
            "reason": state.select_reason,
            "rejected_candidates": [
                {"url": u, "reason": state.rejected_reasons.get(u, "rejected")}
                for u in state.rejected_urls
            ],
        }
    elif state.rejected_urls:
        dataset_info = {
            "rejected_candidates": [
                {"url": u, "reason": state.rejected_reasons.get(u, "rejected")}
                for u in state.rejected_urls
            ]
        }

    merged_limitations = list(dict.fromkeys([*state.limitations, *limitations]))
    if status != RunStatus.COMPLETED and not merged_limitations:
        merged_limitations.append("Run did not complete all planned steps.")
    if status == RunStatus.COMPLETED and not merged_limitations:
        merged_limitations.append(
            "Observational dataset analysis: observed associations do not establish causation."
        )

    insights = (
        [i for i in state.insights if i.grounded]
        if status == RunStatus.COMPLETED
        else list(state.insights)
    )

    return Report(
        run_id=run_id,
        goal=state.goal,
        status=status,
        assumptions=list(state.assumptions),
        dataset=dataset_info,
        cleaning_log=list(state.cleaning_log),
        insights=insights,
        charts=list(state.charts),
        initial_plan=state.initial_plan,
        final_plan=state.plan,
        tools_used=list(state.tools_used),
        recoveries=list(state.recoveries),
        usage=usage,
        duration_s=round(max(0.0, duration_s), 3),
        limitations=merged_limitations,
    )


def _render_markdown(report: Report) -> str:
    diff_lines = _compute_plan_diff_lines(report.initial_plan, report.final_plan)
    parts: list[str] = [
        f"# Analysis Report ({report.run_id})",
        "",
        f"**Status:** `{report.status.value}`  ",
        f"**Duration:** {report.duration_s:.2f}s",
        "",
        "## 1. Goal and assumptions",
        "",
        f"**Goal:** {report.goal}",
        "",
    ]
    if report.assumptions:
        parts.extend(f"- {a}" for a in report.assumptions)
    else:
        parts.append("- No additional assumptions.")

    parts.extend(["", "## 2. Dataset", ""])
    if report.dataset and report.dataset.get("title"):
        ds = report.dataset
        parts.extend(
            [
                f"- **Title:** {ds.get('title')}",
                f"- **Source:** {ds.get('source')}",
                f"- **URL:** {ds.get('url')}",
                f"- **License:** {ds.get('license')}",
                f"- **Shape:** {ds.get('rows')} rows x {ds.get('columns')} columns",
                f"- **Why chosen:** {ds.get('reason')}",
            ]
        )
    else:
        parts.append("- No dataset selected or profiled.")
    rejected = report.dataset.get("rejected_candidates", []) if report.dataset else []
    if rejected:
        parts.append("- **Rejected candidates:**")
        for r in rejected:
            parts.append(f"  - `{r.get('url')}`: {r.get('reason')}")

    parts.extend(["", "## 3. Cleaning log", ""])
    if report.cleaning_log:
        parts.extend(f"- `{line}`" for line in report.cleaning_log)
    else:
        parts.append("- No cleaning actions logged.")

    parts.extend(["", "## 4. Insights", ""])
    if report.insights:
        for ins in report.insights:
            badge = f"grounded ✓ (`{ins.evidence_id}`)" if ins.grounded else "ungrounded ✗"
            unit = f" {ins.unit}" if ins.unit else ""
            parts.append(f"### {ins.id}: {ins.value}{unit} — {badge}")
            parts.append("")
            parts.append(ins.claim)
            if ins.chart:
                parts.append(f"\n![{ins.id}]({ins.chart})")
            if ins.caveats:
                parts.append("\nCaveats: " + "; ".join(ins.caveats))
            parts.append("")
    else:
        parts.append("No grounded insights produced.")

    parts.extend(["", "## 5. Execution summary", ""])
    parts.append(f"- **Tools used:** {', '.join(report.tools_used) or 'none'}")
    parts.append(
        f"- **Usage:** steps={report.usage.steps_used}, retries={report.usage.retries}, "
        f"replans={report.usage.replans}, llm_calls={report.usage.llm_calls}, "
        f"tokens={report.usage.input_tokens}+{report.usage.output_tokens}, "
        f"est_cost=${report.usage.estimated_cost_usd:.4f}, duration={report.duration_s:.2f}s"
    )
    if diff_lines:
        parts.append("- **Plan diff (initial vs final):**")
        parts.extend(f"  - `{ln}`" for ln in diff_lines)
    if report.recoveries:
        parts.extend(
            [
                "",
                "| Step | Error | Strategy | Attempt | Outcome | Detail |",
                "|---|---|---|---|---|---|",
            ]
        )
        for r in report.recoveries:
            outcome = "✓" if r.succeeded else "✗"
            parts.append(
                f"| {r.step_id or '-'} | `{r.error_kind.value}` | "
                f"`{r.strategy.value}` | {r.attempt} | {outcome} | {r.detail} |"
            )

    parts.extend(["", "## 6. Limitations and confidence", ""])
    for lim in report.limitations:
        parts.append(f"- {lim}")
    parts.append("")
    return "\n".join(parts)


def write_report(report: Report, run_dir: Path) -> dict[str, Path]:
    """Write report.json, report.md, and report.html into run_dir."""
    run_dir.mkdir(parents=True, exist_ok=True)
    json_path = run_dir / "report.json"
    md_path = run_dir / "report.md"
    html_path = run_dir / "report.html"

    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    md_path.write_text(_render_markdown(report), encoding="utf-8")

    env = Environment(
        loader=PackageLoader("agent", "templates"),
        autoescape=True,
    )
    template = env.get_template("report.html.j2")
    diff_text = "\n".join(_compute_plan_diff_lines(report.initial_plan, report.final_plan))
    html_text = template.render(report=report, plan_diff=diff_text)
    html_path.write_text(html_text, encoding="utf-8")

    return {"json": json_path, "md": md_path, "html": html_path}
