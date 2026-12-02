"""Sandboxed Python execution tool for cleaning, analysis, and charting."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent.errors import CodeError, TransientError
from agent.sandbox import ast_guard, runner
from agent.schemas import ToolName
from agent.tools.base import Tool, ToolContext

_MAX_STDOUT_CHARS = 20480
_EXEC_ID_RE = re.compile(r"^E(\d+)\.py$")


class PythonExecutorArgs(BaseModel):
    """Arguments for python_executor."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    purpose: Literal["clean", "analyze", "chart"]
    timeout_s: float | None = Field(default=None, gt=0.0)


class PythonExecutorTool(Tool):
    """Executes generated Python scripts inside the AST-guarded sandbox."""

    name: ClassVar[ToolName] = ToolName.PYTHON_EXECUTOR
    description: ClassVar[str] = (
        "Run Python code in a restricted sandbox to clean data, run analyses, or save charts."
    )
    args_model: ClassVar[type[BaseModel]] = PythonExecutorArgs

    def __init__(self) -> None:
        self._id_lock = threading.Lock()

    def _next_execution_id(self, exec_dir: Path) -> str:
        with self._id_lock:
            exec_dir.mkdir(parents=True, exist_ok=True)
            max_idx = 0
            for p in exec_dir.iterdir():
                m = _EXEC_ID_RE.match(p.name)
                if m:
                    max_idx = max(max_idx, int(m.group(1)))
            return f"E{max_idx + 1}"

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, PythonExecutorArgs)
        ast_guard.check(args.code)

        timeout_s = args.timeout_s if args.timeout_s is not None else ctx.settings.sandbox_timeout_s
        exec_dir = ctx.run_dir / "exec"
        eid = self._next_execution_id(exec_dir)

        out = runner.run(
            args.code,
            ctx.run_dir,
            timeout_s=timeout_s,
            execution_id=eid,
        )
        (exec_dir / f"{eid}.out.txt").write_text(out.stdout, encoding="utf-8")

        if out.timed_out:
            raise TransientError(
                f"Execution {eid} ({args.purpose}) timed out after {timeout_s:.1f}s.",
                details={"execution_id": eid, "timeout_s": timeout_s},
            )

        if out.returncode != 0:
            raise CodeError(
                f"Execution {eid} ({args.purpose}) failed with exit code {out.returncode}.",
                details={
                    "execution_id": eid,
                    "returncode": out.returncode,
                    "traceback": out.stderr_tail,
                    "stdout_tail": out.stdout[-2000:],
                },
            )

        stdout_trimmed = out.stdout
        if len(stdout_trimmed) > _MAX_STDOUT_CHARS:
            stdout_trimmed = stdout_trimmed[:_MAX_STDOUT_CHARS] + "\n...[stdout truncated]"

        return {
            "execution_id": eid,
            "stdout": stdout_trimmed,
            "stderr_tail": out.stderr_tail,
            "files": out.files,
            "duration_ms": out.duration_ms,
        }
