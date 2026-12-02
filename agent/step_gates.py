"""Profiling, quality gate, and insight grounding step handlers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent.errors import ErrorInfo, ErrorKind, Recovery
from agent.recovery import RecoveryManager
from agent.schemas import EventType, Insight, RunStatus, Step, ToolName
from agent.state import RunState
from agent.tracing import Tracer
from agent.verifier import Verifier


def run_profile_step(
    recovery: RecoveryManager,
    verifier: Verifier,
    tracer: Tracer,
    state: RunState,
    step: Step,
) -> ErrorInfo | None:
    """Profile raw or cleaned data and enforce raw dataset usability with fallback."""
    target_hint = str(step.args_hint.get("target", "")).lower()
    is_clean = target_hint == "clean" or (
        state.profile_raw is not None and state.clean_path is not None and target_hint != "raw"
    )
    path = (
        (state.clean_path or "data/clean.csv") if is_clean else (state.raw_path or "data/raw.csv")
    )
    res = recovery.call_tool(state, ToolName.DATA_PROFILER, {"path": path})
    profile: dict[str, Any] | None = res.data if res.ok else None

    if profile is None:
        err = res.error or ErrorInfo(kind=ErrorKind.PARSE_ERROR, message="Profiling failed")
        if is_clean:
            return err
        profile = recovery.recover_parse_error(state, step, err)

    if is_clean and profile is not None:
        state.profile_clean = profile
        cols_n = len(profile.get("columns", []))
        step.result_summary = f"Cleaned profile: {profile.get('rows')} rows x {cols_n} cols"
        return None

    attempt = 0
    while True:
        if profile is not None:
            dec = verifier.dataset_usable(profile)
            tracer.emit(
                EventType.VERIFIER_DECISION,
                step_id=step.id,
                check="dataset_usable",
                ok=dec.ok,
                action=dec.action.value,
                reasons=dec.reasons,
            )
            if dec.ok:
                state.profile_raw = profile
                step.result_summary = (
                    f"Raw profile: {profile.get('rows')} rows x "
                    f"{len(profile.get('columns', []))} cols"
                )
                return None
            err = ErrorInfo(kind=ErrorKind.DATA_QUALITY, message="; ".join(dec.reasons))
        else:
            err = res.error or ErrorInfo(kind=ErrorKind.PARSE_ERROR, message="Unreadable file")

        attempt += 1
        recovery.emit_error_and_start(
            step_id=step.id,
            error=err,
            strategy=Recovery.DATASET_FALLBACK,
            attempt=attempt,
            detail="Raw dataset unusable; falling back to next candidate.",
        )
        nxt = recovery.reject_and_pick_next(state, err.message)
        if nxt is None:
            recovery.record_result(
                state,
                step_id=step.id,
                error=err,
                strategy=Recovery.DATASET_FALLBACK,
                attempt=attempt,
                succeeded=False,
                detail="No usable candidates remaining.",
            )
            return err
        fetch_err = recovery.fetch_with_fallback(state, step)
        if fetch_err is not None:
            return fetch_err
        prof_res = recovery.call_tool(
            state, ToolName.DATA_PROFILER, {"path": state.raw_path or "data/raw.csv"}
        )
        profile = prof_res.data if prof_res.ok else None
        if profile is not None and verifier.dataset_usable(profile).ok:
            recovery.record_result(
                state,
                step_id=step.id,
                error=err,
                strategy=Recovery.DATASET_FALLBACK,
                attempt=attempt,
                succeeded=True,
                detail=f"Fallback candidate {nxt.title} passed usability check.",
            )


def run_quality_gate(
    recovery: RecoveryManager,
    verifier: Verifier,
    tracer: Tracer,
    state: RunState,
    step: Step,
    generate_clean_code: Callable[[RunState, str], str],
) -> ErrorInfo | None:
    """Verify cleaned dataset against raw profile; re-clean up to 2 times on failure."""
    raw, clean = state.profile_raw or {}, state.profile_clean or {}
    dec = verifier.quality_gate(raw, clean, analysis_questions=state.analysis_questions)
    tracer.emit(
        EventType.VERIFIER_DECISION,
        step_id=step.id,
        check="quality_gate",
        ok=dec.ok,
        action=dec.action.value,
        reasons=dec.reasons,
    )
    if dec.ok:
        step.result_summary = "Quality gate passed."
        return None

    err = ErrorInfo(kind=ErrorKind.DATA_QUALITY, message="; ".join(dec.reasons))
    for attempt in range(1, 3):
        recovery.emit_error_and_start(
            step_id=step.id,
            error=err,
            strategy=Recovery.QUALITY_GATE_REPAIR,
            attempt=attempt,
            detail=f"Re-running cleaning with feedback: {dec.feedback}",
        )
        clean_code = generate_clean_code(state, dec.feedback)
        clean_err = recovery.execute_code_with_repair(state, step, "clean", clean_code)
        if clean_err is None:
            prof = recovery.call_tool(
                state, ToolName.DATA_PROFILER, {"path": state.clean_path or "data/clean.csv"}
            )
            if prof.ok and prof.data is not None:
                state.profile_clean = prof.data
                dec = verifier.quality_gate(
                    raw, prof.data, analysis_questions=state.analysis_questions
                )
                tracer.emit(
                    EventType.VERIFIER_DECISION,
                    step_id=step.id,
                    check="quality_gate",
                    ok=dec.ok,
                    action=dec.action.value,
                    reasons=dec.reasons,
                )
                if dec.ok:
                    recovery.record_result(
                        state,
                        step_id=step.id,
                        error=err,
                        strategy=Recovery.QUALITY_GATE_REPAIR,
                        attempt=attempt,
                        succeeded=True,
                        detail="Re-cleaned dataset passed quality gate.",
                    )
                    step.result_summary = "Quality gate passed after re-cleaning."
                    return None
                err = ErrorInfo(kind=ErrorKind.DATA_QUALITY, message="; ".join(dec.reasons))
        else:
            err = clean_err
        recovery.record_result(
            state,
            step_id=step.id,
            error=err,
            strategy=Recovery.QUALITY_GATE_REPAIR,
            attempt=attempt,
            succeeded=False,
            detail=err.message,
        )
    return err


def run_grounding_check(
    recovery: RecoveryManager,
    verifier: Verifier,
    tracer: Tracer,
    state: RunState,
    step: Step,
    extract_insights_fn: Callable[[RunState], list[Insight]],
) -> ErrorInfo | None:
    """Verify every insight against RESULT lines; retry extraction once if any fail."""
    checked = verifier.ground_insights(state.insights, state.executions)
    grounded = [i for i in checked if i.grounded]
    dropped = len(checked) - len(grounded)
    tracer.emit(
        EventType.VERIFIER_DECISION,
        step_id=step.id,
        check="grounding",
        ok=len(grounded) > 0 and dropped == 0,
        action="ok" if (len(grounded) > 0 and dropped == 0) else "retry",
        reasons=[f"{len(grounded)}/{len(checked)} insights grounded."],
    )
    if dropped > 0 or not grounded:
        err = ErrorInfo(
            kind=ErrorKind.LLM_OUTPUT_INVALID,
            message=f"{dropped} ungrounded insight(s) dropped; retrying extraction once.",
        )
        recovery.emit_error_and_start(
            step_id=step.id,
            error=err,
            strategy=Recovery.REASK_LLM,
            attempt=1,
            detail="Retrying insight extraction for strictly grounded insights.",
        )
        checked = verifier.ground_insights(extract_insights_fn(state), state.executions)
        grounded = [i for i in checked if i.grounded]
        recovery.record_result(
            state,
            step_id=step.id,
            error=err,
            strategy=Recovery.REASK_LLM,
            attempt=1,
            succeeded=len(grounded) > 0,
            detail=f"{len(grounded)}/{len(checked)} insights grounded after retry.",
        )
    state.insights = grounded
    if not state.insights:
        state.status = RunStatus.PARTIAL
        state.limitations.append("No proposed insights passed grounding verification.")
        step.result_summary = "0 grounded insights remaining (marked PARTIAL)."
        return None
    step.result_summary = f"{len(state.insights)} insight(s) passed grounding check."
    return None
