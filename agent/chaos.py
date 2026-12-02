"""Chaos fault injection for demonstrating and testing autonomous recovery."""

from __future__ import annotations

import csv
import io
import threading
import time
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from agent.errors import CodeError, DeadLinkError
from agent.schemas import EventType, ToolName
from agent.tools.base import Tool, ToolContext
from agent.tools.registry import ToolRegistry


class ChaosScenario(StrEnum):
    """Supported deliberate fault-injection scenarios (--chaos)."""

    DEAD_LINK = "dead_link"
    BAD_ENCODING = "bad_encoding"
    CODE_BUG = "code_bug"
    TIMEOUT = "timeout"
    POISONED_DATA = "poisoned_data"
    AMBIGUOUS_GOAL = "ambiguous_goal"


class _ChaosToolProxy(Tool):
    """Proxy wrapping a real Tool to inject configured chaos faults once."""

    def __init__(self, inner: Tool, injector: FaultInjector) -> None:
        self._inner = inner
        self._injector = injector
        self.name = inner.name  # type: ignore[misc]
        self.description = inner.description  # type: ignore[misc]
        self.args_model = inner.args_model  # type: ignore[misc]

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        return self._injector.run_with_chaos(self._inner, args, ctx)


def _rewrite_as_latin1(file_path: Path) -> None:
    if not file_path.exists():
        return
    raw_bytes = file_path.read_bytes()
    text = raw_bytes.decode("utf-8", errors="replace")
    # Prepend/inject non-UTF-8 latin-1 characters so UTF-8 decoding fails deterministically.
    lines = text.splitlines()
    if lines:
        lines[0] = lines[0].replace(",", ",")
        if len(lines) > 1:
            if "," in lines[1]:
                lines[1] = "País_Año_Café," + lines[1].split(",", 1)[-1]
            else:
                lines[1] = "País_Café"
        else:
            lines.append("País,Año,Valor")
            lines.append("España,2020,42.5")
    else:
        lines = ["País,Año,Valor", "España,2020,42.5"]
    file_path.write_bytes(("\n".join(lines) + "\n").encode("latin-1", errors="replace"))


def _poison_numeric_values(file_path: Path) -> None:
    if not file_path.exists():
        return
    raw_text = file_path.read_text(encoding="utf-8", errors="replace")
    reader = list(csv.reader(io.StringIO(raw_text)))
    if len(reader) < 2:
        return
    header = reader[0]
    rows = reader[1:]
    # Null out ~80% of rows across all non-first columns so numeric stats fail quality checks.
    cutoff = max(1, int(len(rows) * 0.8))
    for i in range(cutoff):
        for col_idx in range(1, len(rows[i])):
            rows[i][col_idx] = ""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    file_path.write_text(buf.getvalue(), encoding="utf-8")


class FaultInjector:
    """Wraps a ToolRegistry and injects each configured ChaosScenario exactly once."""

    def __init__(self, scenarios: set[ChaosScenario], tracer: Any) -> None:
        self.scenarios = set(scenarios)
        self._tracer = tracer
        self._fired: set[ChaosScenario] = set()
        self._lock = threading.Lock()

    def _claim(self, scenario: ChaosScenario) -> bool:
        with self._lock:
            if scenario not in self.scenarios or scenario in self._fired:
                return False
            self._fired.add(scenario)
            return True

    def transform_goal(self, goal: str) -> str:
        """Replace the user goal with an ambiguous prompt when AMBIGUOUS_GOAL is enabled."""
        if self._claim(ChaosScenario.AMBIGUOUS_GOAL):
            self._tracer.emit(
                EventType.CHAOS_INJECTED,
                scenario=ChaosScenario.AMBIGUOUS_GOAL.value,
                detail="Replaced goal with ambiguous request 'analyze some data'.",
            )
            return "analyze some data"
        return goal

    def wrap(self, registry: ToolRegistry) -> ToolRegistry:
        """Return a new ToolRegistry whose tools apply configured fault injections."""
        if not self.scenarios:
            return registry
        wrapped = ToolRegistry()
        for name in registry.names():
            wrapped.register(_ChaosToolProxy(registry.get(name), self))
        return wrapped

    def run_with_chaos(self, tool: Tool, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        """Run a tool while applying pre- or post-execution chaos scenarios."""
        if tool.name == ToolName.DATASET_FETCH:
            if self._claim(ChaosScenario.DEAD_LINK):
                url = getattr(args, "url", "<unknown>")
                self._tracer.emit(
                    EventType.CHAOS_INJECTED,
                    scenario=ChaosScenario.DEAD_LINK.value,
                    tool=tool.name.value,
                    detail=f"Simulated HTTP 404 dead link for {url}",
                )
                raise DeadLinkError(
                    f"Injected dead link fault (HTTP 404) for {url}",
                    details={"url": url, "chaos": True},
                )

            if self._claim(ChaosScenario.TIMEOUT):
                stall_s = ctx.settings.tool_timeout_s + 0.5
                detail = (
                    f"Simulating timeout stall ({stall_s:.2f}s > "
                    f"{ctx.settings.tool_timeout_s:.2f}s)"
                )
                self._tracer.emit(
                    EventType.CHAOS_INJECTED,
                    scenario=ChaosScenario.TIMEOUT.value,
                    tool=tool.name.value,
                    detail=detail,
                )
                time.sleep(stall_s)

        mutated_code: str | None = None
        if tool.name == ToolName.PYTHON_EXECUTOR:
            if self._claim(ChaosScenario.CODE_BUG):
                self._tracer.emit(
                    EventType.CHAOS_INJECTED,
                    scenario=ChaosScenario.CODE_BUG.value,
                    tool=tool.name.value,
                    detail="Injected nonexistent column KeyError into generated Python script.",
                )
                orig_code = str(getattr(args, "code", ""))
                mutated_code = (
                    orig_code
                    + "\n# CHAOS_INJECTED: reference nonexistent column\n"
                    + "raise KeyError('__chaos_nonexistent_column__')\n"
                )
                args = args.model_copy(update={"code": mutated_code})

        try:
            result = tool.run(args, ctx)
        except CodeError as exc:
            if mutated_code is not None:
                exc.details["chaos_mutated"] = True
                exc.details["executed_code"] = mutated_code
            raise

        if tool.name == ToolName.DATASET_FETCH:
            rel_path = result.get("path")
            if isinstance(rel_path, str):
                target = ctx.run_dir / rel_path
                if self._claim(ChaosScenario.BAD_ENCODING):
                    _rewrite_as_latin1(target)
                    result["encoding"] = "utf-8"
                    self._tracer.emit(
                        EventType.CHAOS_INJECTED,
                        scenario=ChaosScenario.BAD_ENCODING.value,
                        tool=tool.name.value,
                        detail=f"Rewrote {rel_path} as latin-1 while claiming UTF-8.",
                    )
                if self._claim(ChaosScenario.POISONED_DATA):
                    _poison_numeric_values(target)
                    self._tracer.emit(
                        EventType.CHAOS_INJECTED,
                        scenario=ChaosScenario.POISONED_DATA.value,
                        tool=tool.name.value,
                        detail=f"Nulled out ~80% of numeric values in {rel_path}.",
                    )

        return result
