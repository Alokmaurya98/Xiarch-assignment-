"""Typed error taxonomy and recovery policy for the autonomous data analyst agent."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorKind(StrEnum):
    """All categorized failure modes in the agent."""

    TRANSIENT = "transient"
    RATE_LIMITED = "rate_limited"
    DEAD_LINK = "dead_link"
    PARSE_ERROR = "parse_error"
    CODE_ERROR = "code_error"
    SANDBOX_VIOLATION = "sandbox_violation"
    DATA_QUALITY = "data_quality"
    TOO_LARGE = "too_large"
    TOOL_OUTPUT_INVALID = "tool_output_invalid"
    BAD_INPUT = "bad_input"
    LLM_OUTPUT_INVALID = "llm_output_invalid"
    AMBIGUOUS_GOAL = "ambiguous_goal"
    BUDGET_EXCEEDED = "budget_exceeded"


class Recovery(StrEnum):
    """Recovery strategy associated with an error kind."""

    RETRY_BACKOFF = "retry_backoff"
    DATASET_FALLBACK = "dataset_fallback"
    RE_DETECT_OR_PARSE = "re_detect_or_parse"
    CODE_REPAIR = "code_repair"
    QUALITY_GATE_REPAIR = "quality_gate_repair"
    FIX_ARGS_OR_FALLBACK = "fix_args_or_fallback"
    REASK_LLM = "reask_llm"
    STATE_ASSUMPTIONS = "state_assumptions"
    ABORT_PARTIAL = "abort_partial"


RECOVERY_POLICY: dict[ErrorKind, Recovery] = {
    ErrorKind.TRANSIENT: Recovery.RETRY_BACKOFF,
    ErrorKind.RATE_LIMITED: Recovery.RETRY_BACKOFF,
    ErrorKind.DEAD_LINK: Recovery.DATASET_FALLBACK,
    ErrorKind.PARSE_ERROR: Recovery.RE_DETECT_OR_PARSE,
    ErrorKind.CODE_ERROR: Recovery.CODE_REPAIR,
    ErrorKind.SANDBOX_VIOLATION: Recovery.CODE_REPAIR,
    ErrorKind.DATA_QUALITY: Recovery.QUALITY_GATE_REPAIR,
    ErrorKind.TOO_LARGE: Recovery.DATASET_FALLBACK,
    ErrorKind.TOOL_OUTPUT_INVALID: Recovery.FIX_ARGS_OR_FALLBACK,
    ErrorKind.BAD_INPUT: Recovery.FIX_ARGS_OR_FALLBACK,
    ErrorKind.LLM_OUTPUT_INVALID: Recovery.REASK_LLM,
    ErrorKind.AMBIGUOUS_GOAL: Recovery.STATE_ASSUMPTIONS,
    ErrorKind.BUDGET_EXCEEDED: Recovery.ABORT_PARTIAL,
}


class ErrorInfo(BaseModel):
    """Serializable error payload returned in ToolResult and stored in TraceEvent."""

    model_config = ConfigDict(extra="forbid")

    kind: ErrorKind
    message: str
    retryable: bool = False
    retry_after_s: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    suggested_recovery: Recovery | None = None

    def model_post_init(self, __context: Any) -> None:
        if self.suggested_recovery is None:
            self.suggested_recovery = RECOVERY_POLICY[self.kind]


class AgentError(Exception):
    """Base typed exception raised inside tools, sandbox, budget, and LLM layers."""

    kind: ErrorKind = ErrorKind.TRANSIENT
    default_retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        retryable: bool | None = None,
        retry_after_s: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = self.default_retryable if retryable is None else retryable
        self.retry_after_s = retry_after_s
        self.details = dict(details) if details else {}

    def to_info(self) -> ErrorInfo:
        """Convert this exception into a serializable ErrorInfo model."""
        return ErrorInfo(
            kind=self.kind,
            message=self.message,
            retryable=self.retryable,
            retry_after_s=self.retry_after_s,
            details=self.details,
            suggested_recovery=RECOVERY_POLICY[self.kind],
        )


class TransientError(AgentError):
    """Temporary network, timeout, or upstream 5xx error."""

    kind = ErrorKind.TRANSIENT
    default_retryable = True


class RateLimitedError(AgentError):
    """HTTP 429 or upstream rate limit error."""

    kind = ErrorKind.RATE_LIMITED
    default_retryable = True


class DeadLinkError(AgentError):
    """HTTP 404/410 or unreachable dataset URL."""

    kind = ErrorKind.DEAD_LINK
    default_retryable = False


class ParseError(AgentError):
    """Dataset cannot be parsed with expected format/encoding/delimiter."""

    kind = ErrorKind.PARSE_ERROR
    default_retryable = False


class CodeError(AgentError):
    """Generated Python code failed during execution."""

    kind = ErrorKind.CODE_ERROR
    default_retryable = False


class SandboxViolationError(AgentError):
    """Generated Python code violated sandbox AST or path rules."""

    kind = ErrorKind.SANDBOX_VIOLATION
    default_retryable = False


class DataQualityError(AgentError):
    """Dataset failed usability or cleaning quality gate checks."""

    kind = ErrorKind.DATA_QUALITY
    default_retryable = False


class TooLargeError(AgentError):
    """Dataset exceeds configured download or memory limits."""

    kind = ErrorKind.TOO_LARGE
    default_retryable = False


class ToolOutputInvalidError(AgentError):
    """Tool returned empty or malformed output."""

    kind = ErrorKind.TOOL_OUTPUT_INVALID
    default_retryable = False


class BadInputError(AgentError):
    """Invalid tool arguments or non-retryable 4xx client error."""

    kind = ErrorKind.BAD_INPUT
    default_retryable = False


class LLMOutputInvalidError(AgentError):
    """LLM failed to return valid structured output even after repair."""

    kind = ErrorKind.LLM_OUTPUT_INVALID
    default_retryable = False


class AmbiguousGoalError(AgentError):
    """User goal is underspecified and requires explicit assumptions."""

    kind = ErrorKind.AMBIGUOUS_GOAL
    default_retryable = False


class BudgetExceededError(AgentError):
    """Run exceeded step, LLM call, or wall-clock budget."""

    kind = ErrorKind.BUDGET_EXCEEDED
    default_retryable = False


_KIND_TO_EXCEPTION: dict[ErrorKind, type[AgentError]] = {
    ErrorKind.TRANSIENT: TransientError,
    ErrorKind.RATE_LIMITED: RateLimitedError,
    ErrorKind.DEAD_LINK: DeadLinkError,
    ErrorKind.PARSE_ERROR: ParseError,
    ErrorKind.CODE_ERROR: CodeError,
    ErrorKind.SANDBOX_VIOLATION: SandboxViolationError,
    ErrorKind.DATA_QUALITY: DataQualityError,
    ErrorKind.TOO_LARGE: TooLargeError,
    ErrorKind.TOOL_OUTPUT_INVALID: ToolOutputInvalidError,
    ErrorKind.BAD_INPUT: BadInputError,
    ErrorKind.LLM_OUTPUT_INVALID: LLMOutputInvalidError,
    ErrorKind.AMBIGUOUS_GOAL: AmbiguousGoalError,
    ErrorKind.BUDGET_EXCEEDED: BudgetExceededError,
}


def error_from_kind(
    kind: ErrorKind,
    message: str,
    *,
    retryable: bool | None = None,
    retry_after_s: float | None = None,
    details: dict[str, Any] | None = None,
) -> AgentError:
    """Instantiate the typed AgentError subclass for the given ErrorKind."""
    exc_cls = _KIND_TO_EXCEPTION[kind]
    return exc_cls(
        message,
        retryable=retryable,
        retry_after_s=retry_after_s,
        details=details,
    )
