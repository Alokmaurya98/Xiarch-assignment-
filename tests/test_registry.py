"""Tests for agent.tools.registry validation, error normalization, and timeouts."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel, ConfigDict, Field

from agent.config import Settings
from agent.errors import ErrorKind, error_from_kind
from agent.schemas import EventType, ToolName, TraceEvent
from agent.tools.base import Tool, ToolContext
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


class _DummyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: str = "ok"
    count: int = Field(default=1, ge=1)
    sleep_s: float = 0.0


class _DummyTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATASET_SEARCH
    description: ClassVar[str] = "Dummy test tool"
    args_model: ClassVar[type[BaseModel]] = _DummyArgs

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, _DummyArgs)
        if args.sleep_s > 0:
            time.sleep(args.sleep_s)
        if args.mode == "unexpected":
            raise RuntimeError("boom!")
        if args.mode != "ok":
            raise error_from_kind(ErrorKind(args.mode), f"simulated {args.mode}")
        return {"echo": args.count}


def _ctx(tmp_path: Path, timeout_s: float = 2.0) -> tuple[ToolContext, list[TraceEvent]]:
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)
    ctx = ToolContext(
        run_dir=tracer.run_dir,
        settings=Settings(tool_timeout_s=timeout_s),
        tracer=tracer,
    )
    return ctx, events


def test_registry_success_and_describe(tmp_path: Path) -> None:
    reg = ToolRegistry()
    reg.register(_DummyTool())
    assert "dataset_search(mode, count, sleep_s): Dummy test tool" in reg.describe()

    ctx, events = _ctx(tmp_path)
    res = reg.call(ToolName.DATASET_SEARCH, {"count": 4}, ctx, attempt=2)
    ctx.tracer.close()

    assert res.ok
    assert res.data == {"echo": 4}
    assert res.attempt == 2
    assert res.duration_ms >= 0
    assert [e.type for e in events] == [EventType.TOOL_CALLED, EventType.TOOL_RESULT]


def test_registry_invalid_args_and_missing_tool(tmp_path: Path) -> None:
    reg = ToolRegistry()
    reg.register(_DummyTool())
    ctx, _ = _ctx(tmp_path)

    bad_args = reg.call(ToolName.DATASET_SEARCH, {"count": 0}, ctx)
    assert not bad_args.ok
    assert bad_args.error is not None
    assert bad_args.error.kind == ErrorKind.BAD_INPUT

    missing = reg.call(ToolName.DATA_PROFILER, {}, ctx)
    assert not missing.ok
    assert missing.error is not None
    assert missing.error.kind == ErrorKind.BAD_INPUT
    ctx.tracer.close()


@pytest.mark.parametrize("kind", list(ErrorKind))
def test_registry_normalizes_every_error_kind(tmp_path: Path, kind: ErrorKind) -> None:
    reg = ToolRegistry()
    reg.register(_DummyTool())
    ctx, _ = _ctx(tmp_path)

    res = reg.call(ToolName.DATASET_SEARCH, {"mode": kind.value}, ctx)
    ctx.tracer.close()

    assert not res.ok
    assert res.error is not None
    assert res.error.kind == kind


def test_registry_unexpected_exception_and_timeout(tmp_path: Path) -> None:
    reg = ToolRegistry()
    reg.register(_DummyTool())
    ctx, _ = _ctx(tmp_path, timeout_s=0.05)

    unexp = reg.call(ToolName.DATASET_SEARCH, {"mode": "unexpected"}, ctx)
    assert not unexp.ok
    assert unexp.error is not None
    assert unexp.error.kind == ErrorKind.TOOL_OUTPUT_INVALID
    assert unexp.error.details["exception_type"] == "RuntimeError"

    timed_out = reg.call(ToolName.DATASET_SEARCH, {"sleep_s": 0.3}, ctx)
    assert not timed_out.ok
    assert timed_out.error is not None
    assert timed_out.error.kind == ErrorKind.TRANSIENT
    ctx.tracer.close()
