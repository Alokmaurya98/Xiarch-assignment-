"""Tests for agent.errors taxonomy, recovery mapping, and exceptions."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.errors import (
    RECOVERY_POLICY,
    AgentError,
    BudgetExceededError,
    CodeError,
    DeadLinkError,
    ErrorInfo,
    ErrorKind,
    RateLimitedError,
    Recovery,
    TransientError,
    error_from_kind,
)


def test_recovery_policy_covers_all_13_error_kinds() -> None:
    assert len(ErrorKind) == 13
    assert set(RECOVERY_POLICY.keys()) == set(ErrorKind)
    assert RECOVERY_POLICY[ErrorKind.DEAD_LINK] == Recovery.DATASET_FALLBACK
    assert RECOVERY_POLICY[ErrorKind.CODE_ERROR] == Recovery.CODE_REPAIR


def test_error_from_kind_creates_typed_exception() -> None:
    err = error_from_kind(
        ErrorKind.RATE_LIMITED,
        "Slow down",
        retry_after_s=2.5,
        details={"status": 429},
    )
    assert isinstance(err, RateLimitedError)
    assert isinstance(err, AgentError)
    assert err.retryable is True
    assert err.retry_after_s == 2.5
    info = err.to_info()
    assert info.kind == ErrorKind.RATE_LIMITED
    assert info.suggested_recovery == Recovery.RETRY_BACKOFF
    assert info.details == {"status": 429}


@pytest.mark.parametrize("kind", list(ErrorKind))
def test_every_error_kind_round_trips(kind: ErrorKind) -> None:
    err = error_from_kind(kind, f"msg for {kind}")
    info = err.to_info()
    assert info.kind == kind
    assert info.suggested_recovery == RECOVERY_POLICY[kind]


def test_error_info_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ErrorInfo(kind=ErrorKind.TRANSIENT, message="x", extra_field="bad")  # type: ignore[call-arg]


def test_exception_defaults() -> None:
    t = TransientError("timeout")
    assert t.retryable is True
    d = DeadLinkError("404")
    assert d.retryable is False
    c = CodeError("KeyError", details={"traceback": "..."})
    assert c.details["traceback"] == "..."
    b = BudgetExceededError("over limit")
    assert b.to_info().suggested_recovery == Recovery.ABORT_PARTIAL
