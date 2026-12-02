"""Tool registry with strict Pydantic validation, timeouts, and error normalization."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

from pydantic import ValidationError

from agent.errors import (
    AgentError,
    BadInputError,
    ToolOutputInvalidError,
    TransientError,
)
from agent.schemas import EventType, ToolName, ToolResult
from agent.tools.base import Tool, ToolContext


def _sanitize_args_for_trace(raw_args: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in raw_args.items():
        if isinstance(v, str) and len(v) > 500:
            out[k] = v[:500] + "... [truncated]"
        else:
            out[k] = v
    return out


class ToolRegistry:
    """Stores tools and executes them safely, always returning ToolResult."""

    def __init__(self) -> None:
        self._tools: dict[ToolName, Tool] = {}

    def register(self, tool: Tool) -> None:
        """Register a tool instance under its ToolName."""
        self._tools[tool.name] = tool

    def get(self, name: ToolName) -> Tool:
        """Retrieve a registered tool or raise KeyError."""
        return self._tools[name]

    def has(self, name: ToolName) -> bool:
        """Return True if the tool is registered."""
        return name in self._tools

    def names(self) -> list[ToolName]:
        """Return registered tool names."""
        return list(self._tools.keys())

    def describe(self) -> str:
        """Render a concise tool summary for planner prompts."""
        lines: list[str] = []
        for name, tool in self._tools.items():
            fields = ", ".join(tool.args_model.model_fields.keys())
            lines.append(f"- {name.value}({fields}): {tool.description}")
        return "\n".join(lines)

    def call(
        self,
        name: ToolName,
        raw_args: dict[str, Any],
        ctx: ToolContext,
        *,
        attempt: int = 1,
    ) -> ToolResult:
        """Validate args, execute tool with timeout, and return a normalized ToolResult."""
        started = time.monotonic()
        ctx.tracer.emit(
            EventType.TOOL_CALLED,
            tool=name.value,
            args=_sanitize_args_for_trace(raw_args),
            attempt=attempt,
        )

        result: ToolResult
        try:
            tool = self._tools.get(name)
            if tool is None:
                raise BadInputError(f"Tool '{name.value}' is not registered.")

            try:
                parsed_args = tool.args_model.model_validate(raw_args)
            except ValidationError as exc:
                raise BadInputError(
                    f"Invalid arguments for tool '{name.value}': {exc}",
                    details={"validation_error": str(exc)},
                ) from exc

            requested_timeout = getattr(parsed_args, "timeout_s", None)
            timeout_s = ctx.settings.tool_timeout_s
            if isinstance(requested_timeout, (int, float)) and requested_timeout > 0:
                timeout_s = max(timeout_s, float(requested_timeout) + 2.0)

            pool = ThreadPoolExecutor(max_workers=1)
            future = pool.submit(tool.run, parsed_args, ctx)
            try:
                data = future.result(timeout=timeout_s)
            except FuturesTimeoutError as exc:
                pool.shutdown(wait=False, cancel_futures=True)
                raise TransientError(
                    f"Tool '{name.value}' timed out after {timeout_s:.2f}s.",
                    details={"timeout_s": timeout_s},
                ) from exc
            else:
                pool.shutdown(wait=False)

            duration_ms = round((time.monotonic() - started) * 1000.0, 2)
            result = ToolResult(
                tool=name,
                ok=True,
                data=data,
                duration_ms=duration_ms,
                attempt=attempt,
            )
        except AgentError as exc:
            duration_ms = round((time.monotonic() - started) * 1000.0, 2)
            result = ToolResult(
                tool=name,
                ok=False,
                error=exc.to_info(),
                duration_ms=duration_ms,
                attempt=attempt,
            )
        except Exception as exc:
            duration_ms = round((time.monotonic() - started) * 1000.0, 2)
            wrapped = ToolOutputInvalidError(
                f"Tool '{name.value}' raised unexpected {type(exc).__name__}: {exc}",
                details={"exception_type": type(exc).__name__},
            )
            result = ToolResult(
                tool=name,
                ok=False,
                error=wrapped.to_info(),
                duration_ms=duration_ms,
                attempt=attempt,
            )

        ctx.tracer.emit(
            EventType.TOOL_RESULT,
            tool=name.value,
            ok=result.ok,
            duration_ms=result.duration_ms,
            attempt=attempt,
            error_kind=result.error.kind.value if result.error else None,
            error_message=result.error.message if result.error else None,
        )
        return result
