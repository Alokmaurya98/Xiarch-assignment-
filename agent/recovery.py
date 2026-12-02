"""Recovery strategies: backoff retry, dataset fallback, parse recovery, and code repair."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from agent.budget import Budget
from agent.code_repair import execute_code_with_repair
from agent.config import Settings
from agent.errors import AgentError, ErrorInfo, ErrorKind, Recovery
from agent.llm import LLMClient, complete_structured, extract_code
from agent.prompts import PARSE_CODE, SELECT_DATASET
from agent.schemas import (
    DatasetCandidate,
    EventType,
    RecoveryRecord,
    Step,
    ToolName,
    ToolResult,
)
from agent.state import RunState, SelectDatasetPayload
from agent.tools.base import ToolContext
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer
from agent.verifier import Verifier


class RecoveryManager:
    """Encapsulates local error-recovery loops so Executor stays concise."""

    def __init__(
        self,
        *,
        llm: LLMClient,
        registry: ToolRegistry,
        verifier: Verifier,
        tracer: Tracer,
        budget: Budget,
        settings: Settings,
        sleep_fn: Callable[[float], None],
    ) -> None:
        self._llm = llm
        self._registry = registry
        self._verifier = verifier
        self._tracer = tracer
        self.budget = budget
        self._settings = settings
        self._sleep = sleep_fn

    def call_tool(
        self, state: RunState, tool: ToolName, args: dict[str, Any], *, attempt: int = 1
    ) -> ToolResult:
        """Invoke a registered tool while accounting usage and tool tracking."""
        self.budget.count_tool_call()
        if tool.value not in state.tools_used:
            state.tools_used.append(tool.value)
        ctx = ToolContext(
            run_dir=self._tracer.run_dir, settings=self._settings, tracer=self._tracer
        )
        return self._registry.call(tool, args, ctx, attempt=attempt)

    def call_llm_text(self, *, system: str, prompt: str, max_tokens: int = 4096) -> str:
        """Invoke LLM for code/text generation and record budget + LLM_CALLED event."""
        self.budget.check()
        resp = self._llm.complete(
            system=system, messages=[{"role": "user", "content": prompt}], max_tokens=max_tokens
        )
        self.budget.count_llm_call(resp.input_tokens, resp.output_tokens)
        self._tracer.emit(
            EventType.LLM_CALLED,
            attempt=1,
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
        )
        return resp.text

    def emit_error_and_start(
        self,
        *,
        step_id: str | None,
        error: ErrorInfo,
        strategy: Recovery,
        attempt: int,
        detail: str,
    ) -> None:
        """Emit paired ERROR_DETECTED and RECOVERY_STARTED events."""
        self._tracer.emit(
            EventType.ERROR_DETECTED,
            step_id=step_id,
            kind=error.kind.value,
            message=error.message,
            strategy=strategy.value,
        )
        self._tracer.emit(
            EventType.RECOVERY_STARTED,
            step_id=step_id,
            strategy=strategy.value,
            attempt=attempt,
            detail=detail,
        )

    def record_result(
        self,
        state: RunState,
        *,
        step_id: str | None,
        error: ErrorInfo,
        strategy: Recovery,
        attempt: int,
        succeeded: bool,
        detail: str,
    ) -> None:
        """Append RecoveryRecord and emit RECOVERY_RESULT."""
        state.recoveries.append(
            RecoveryRecord(
                step_id=step_id,
                error_kind=error.kind,
                strategy=strategy,
                attempt=attempt,
                succeeded=succeeded,
                detail=detail,
            )
        )
        self._tracer.emit(
            EventType.RECOVERY_RESULT,
            step_id=step_id,
            strategy=strategy.value,
            attempt=attempt,
            succeeded=succeeded,
            detail=detail,
        )

    def call_with_backoff(
        self,
        state: RunState,
        step: Step,
        tool: ToolName,
        args: dict[str, Any],
        *,
        max_retries: int = 3,
    ) -> ToolResult:
        """Call a tool with jittered/Retry-After backoff for transient/rate-limit errors."""
        res = self.call_tool(state, tool, args, attempt=1)
        attempt = 1
        while (
            not res.ok
            and res.error is not None
            and res.error.kind in (ErrorKind.TRANSIENT, ErrorKind.RATE_LIMITED)
            and attempt <= max_retries
        ):
            err = res.error
            delay = (
                err.retry_after_s if err.retry_after_s is not None else min(4.0, 0.2 * (2**attempt))
            )
            self.emit_error_and_start(
                step_id=step.id,
                error=err,
                strategy=Recovery.RETRY_BACKOFF,
                attempt=attempt,
                detail=f"Retrying {tool.value} after {delay:.2f}s backoff.",
            )
            self.budget.count_retry()
            self._sleep(delay)
            attempt += 1
            res = self.call_tool(state, tool, args, attempt=attempt)
            self.record_result(
                state,
                step_id=step.id,
                error=err,
                strategy=Recovery.RETRY_BACKOFF,
                attempt=attempt - 1,
                succeeded=res.ok,
                detail="Retry succeeded."
                if res.ok
                else (res.error.message if res.error else "failed"),
            )
        return res

    def select_candidate(self, state: RunState) -> DatasetCandidate:
        """Ask the LLM to select the best remaining candidate dataset."""
        remaining = [c for c in state.candidates if c.url not in state.rejected_urls]
        if not remaining:
            raise AgentError("No unrejected dataset candidates remaining.")
        cands_json = json.dumps([c.model_dump() for c in remaining], ensure_ascii=True)
        prompt = SELECT_DATASET.format(
            goal=state.goal,
            analysis_questions=json.dumps(state.analysis_questions),
            candidates=cands_json,
            rejected_urls=json.dumps(state.rejected_urls),
        )
        choice: SelectDatasetPayload = complete_structured(
            self._llm,
            system="Select the best tabular dataset candidate from the provided list.",
            prompt=prompt,
            schema=SelectDatasetPayload,
            budget=self.budget,
            tracer=self._tracer,
            max_repairs=1,
        )
        by_url = {c.url: c for c in remaining}
        chosen = by_url.get(choice.url) or remaining[0]
        state.selected = chosen
        state.select_reason = choice.reason or "Selected highest-ranked candidate."
        return chosen

    def reject_and_pick_next(self, state: RunState, reason: str) -> DatasetCandidate | None:
        """Mark the current candidate rejected and pick the next available one."""
        if state.selected is not None and state.selected.url not in state.rejected_urls:
            state.rejected_urls.append(state.selected.url)
            state.rejected_reasons[state.selected.url] = reason
        remaining = [c for c in state.candidates if c.url not in state.rejected_urls]
        if not remaining:
            state.selected = None
            return None
        return self.select_candidate(state)

    def fetch_with_fallback(self, state: RunState, step: Step) -> ErrorInfo | None:
        """Fetch selected candidate; on dead-link/too-large/parse, switch to next candidate."""
        attempt = 0
        while True:
            if state.selected is None:
                return ErrorInfo(kind=ErrorKind.DEAD_LINK, message="No candidate selected.")
            res = self.call_with_backoff(
                state,
                step,
                ToolName.DATASET_FETCH,
                {
                    "url": state.selected.url,
                    "source": state.selected.source,
                    "format_hint": state.selected.format,
                },
            )
            if res.ok and res.data is not None:
                state.raw_path = str(res.data["path"])
                state.raw_encoding = str(res.data.get("encoding", "utf-8"))
                state.raw_delimiter = res.data.get("delimiter")
                step.result_summary = f"Fetched {state.raw_path} ({res.data.get('bytes', 0)} bytes)"
                return None

            err = res.error or ErrorInfo(kind=ErrorKind.DEAD_LINK, message="Fetch failed")
            if err.kind not in (
                ErrorKind.DEAD_LINK,
                ErrorKind.TOO_LARGE,
                ErrorKind.PARSE_ERROR,
                ErrorKind.BAD_INPUT,
                ErrorKind.TRANSIENT,
            ):
                return err

            attempt += 1
            self.emit_error_and_start(
                step_id=step.id,
                error=err,
                strategy=Recovery.DATASET_FALLBACK,
                attempt=attempt,
                detail=f"Rejecting {state.selected.url} and selecting next candidate.",
            )
            nxt = self.reject_and_pick_next(state, err.message)
            if nxt is None:
                self.record_result(
                    state,
                    step_id=step.id,
                    error=err,
                    strategy=Recovery.DATASET_FALLBACK,
                    attempt=attempt,
                    succeeded=False,
                    detail="No fallback dataset candidates remaining.",
                )
                return err
            self.record_result(
                state,
                step_id=step.id,
                error=err,
                strategy=Recovery.DATASET_FALLBACK,
                attempt=attempt,
                succeeded=True,
                detail=f"Switched candidate to {nxt.title} ({nxt.url}).",
            )

    def recover_parse_error(
        self, state: RunState, step: Step, err: ErrorInfo
    ) -> dict[str, Any] | None:
        """Try LLM-written parser via python_executor before falling back to next candidate."""
        raw_path = state.raw_path or "data/raw.csv"
        for attempt in range(1, 3):
            self.emit_error_and_start(
                step_id=step.id,
                error=err,
                strategy=Recovery.RE_DETECT_OR_PARSE,
                attempt=attempt,
                detail=f"Attempting LLM parser recovery #{attempt} for {raw_path}.",
            )
            self.budget.count_retry()
            prompt = PARSE_CODE.format(raw_path=raw_path, error=err.message)
            code = extract_code(
                self.call_llm_text(
                    system="Write Python to normalize a malformed dataset to UTF-8 data/raw.csv.",
                    prompt=prompt,
                )
            )
            exec_res = self.call_tool(
                state, ToolName.PYTHON_EXECUTOR, {"code": code, "purpose": "clean"}, attempt=attempt
            )
            if exec_res.ok:
                prof_res = self.call_tool(state, ToolName.DATA_PROFILER, {"path": "data/raw.csv"})
                if prof_res.ok and prof_res.data is not None:
                    state.raw_path = "data/raw.csv"
                    state.raw_encoding = "utf-8"
                    state.raw_delimiter = ","
                    self.record_result(
                        state,
                        step_id=step.id,
                        error=err,
                        strategy=Recovery.RE_DETECT_OR_PARSE,
                        attempt=attempt,
                        succeeded=True,
                        detail="Normalized raw dataset via LLM parser script.",
                    )
                    return prof_res.data
            self.record_result(
                state,
                step_id=step.id,
                error=err,
                strategy=Recovery.RE_DETECT_OR_PARSE,
                attempt=attempt,
                succeeded=False,
                detail=exec_res.error.message if exec_res.error else "Parser recovery failed.",
            )
        return None

    def execute_code_with_repair(
        self, state: RunState, step: Step, purpose: str, initial_code: str
    ) -> ErrorInfo | None:
        """Delegate sandboxed code execution + REPAIR_CODE loop."""
        return execute_code_with_repair(
            self,
            state=state,
            step=step,
            purpose=purpose,
            initial_code=initial_code,
            tracer=self._tracer,
            settings=self._settings,
        )
