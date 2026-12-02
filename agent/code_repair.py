"""Sandboxed Python execution with REPAIR_CODE recovery loop."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from agent.config import Settings
from agent.errors import ErrorInfo, ErrorKind, Recovery
from agent.llm import extract_code
from agent.prompts import REPAIR_CODE
from agent.schemas import Step, ToolName
from agent.state import ExecutionRecord, RunState
from agent.tracing import Tracer

if TYPE_CHECKING:
    from agent.recovery import RecoveryManager

_CLEAN_LINE_RE = re.compile(r"^CLEAN:\s*(.+)$", re.MULTILINE)


def execute_code_with_repair(
    recovery: RecoveryManager,
    *,
    state: RunState,
    step: Step,
    purpose: str,
    initial_code: str,
    tracer: Tracer,
    settings: Settings,
) -> ErrorInfo | None:
    """Run Python code in sandbox and drive REPAIR_CODE loop without resubmitting identical code."""
    code = initial_code
    seen_codes: list[str] = [code.strip()]
    previous_attempts: list[str] = []

    res = recovery.call_tool(
        state, ToolName.PYTHON_EXECUTOR, {"code": code, "purpose": purpose}, attempt=1
    )
    repairs_used = 0
    while not res.ok and res.error is not None:
        err = res.error
        if err.kind == ErrorKind.TRANSIENT:
            res = recovery.call_with_backoff(
                state,
                step,
                ToolName.PYTHON_EXECUTOR,
                {"code": code, "purpose": purpose},
                max_retries=1,
            )
            if res.ok:
                break
            err = res.error or err

        if err.kind not in (ErrorKind.CODE_ERROR, ErrorKind.SANDBOX_VIOLATION):
            return err

        limit = 2 if err.kind == ErrorKind.SANDBOX_VIOLATION else settings.max_code_repairs
        if repairs_used >= limit:
            return err

        repairs_used += 1
        recovery.emit_error_and_start(
            step_id=step.id,
            error=err,
            strategy=Recovery.CODE_REPAIR,
            attempt=repairs_used,
            detail=f"Requesting code repair #{repairs_used} for {purpose}.",
        )
        recovery.budget.count_retry()

        profile = state.profile_clean if purpose != "clean" else state.profile_raw
        cols = list((profile or {}).get("columns", []))
        traceback_text = str(err.details.get("traceback") or err.message)
        previous_attempts.append(traceback_text[:400])
        failed_code = str(err.details.get("executed_code") or code)
        if err.details.get("chaos_mutated"):
            seen_codes = [failed_code.strip()]

        repair_prompt = REPAIR_CODE.format(
            purpose=purpose,
            code=failed_code,
            error_kind=err.kind.value,
            traceback=traceback_text,
            previous_attempts="\n---\n".join(previous_attempts[:-1]) or "(none)",
            columns=json.dumps(cols),
        )
        repaired = extract_code(
            recovery.call_llm_text(
                system="Fix the failing Python script. Return ONLY the corrected code block.",
                prompt=repair_prompt,
            )
        )
        if repaired.strip() in seen_codes:
            recovery.record_result(
                state,
                step_id=step.id,
                error=err,
                strategy=Recovery.CODE_REPAIR,
                attempt=repairs_used,
                succeeded=False,
                detail="Refused to resubmit identical code from previous failed attempt.",
            )
            return ErrorInfo(
                kind=err.kind,
                message="Code repair returned identical code; refusing to resubmit.",
                details=err.details,
            )

        code = repaired
        seen_codes.append(code.strip())
        res = recovery.call_tool(
            state,
            ToolName.PYTHON_EXECUTOR,
            {"code": code, "purpose": purpose},
            attempt=repairs_used + 1,
        )
        recovery.record_result(
            state,
            step_id=step.id,
            error=err,
            strategy=Recovery.CODE_REPAIR,
            attempt=repairs_used,
            succeeded=res.ok,
            detail="Repaired script succeeded."
            if res.ok
            else f"Repair #{repairs_used} failed: {res.error.message if res.error else 'err'}",
        )

    if res.ok and res.data is not None:
        eid = str(res.data["execution_id"])
        stdout = str(res.data.get("stdout", ""))
        files = [str(f) for f in res.data.get("files", [])]
        state.executions[eid] = ExecutionRecord(
            id=eid, purpose=purpose, code=code, ok=True, stdout=stdout, files=files
        )
        if purpose == "clean":
            if "data/clean.csv" in files or (tracer.run_dir / "data/clean.csv").exists():
                state.clean_path = "data/clean.csv"
            for m in _CLEAN_LINE_RE.finditer(stdout):
                state.cleaning_log.append(m.group(1).strip())
        for f in files:
            if f.startswith("charts/") and f not in state.charts:
                state.charts.append(f)
        step.result_summary = f"Execution {eid} ({purpose}) produced {len(files)} file(s)."
        return None

    return res.error or ErrorInfo(kind=ErrorKind.CODE_ERROR, message="Code execution failed.")
