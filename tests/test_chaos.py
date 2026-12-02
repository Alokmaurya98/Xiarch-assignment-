"""Tests for agent.chaos FaultInjector scenarios."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from agent.chaos import ChaosScenario, FaultInjector
from agent.config import Settings
from agent.errors import ErrorKind
from agent.schemas import EventType, ToolName, TraceEvent
from agent.tools.base import Tool, ToolContext
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


class _FetchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = "https://example.com/data.csv"


class _FakeFetchTool(Tool):
    name: ClassVar[ToolName] = ToolName.DATASET_FETCH
    description: ClassVar[str] = "Fake fetch"
    args_model: ClassVar[type[BaseModel]] = _FetchArgs

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        data_dir = ctx.run_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "raw.csv"
        path.write_text(
            "country,year,value\nUSA,2020,100\nCAN,2020,50\nMEX,2020,40\nGBR,2020,60\nFRA,2020,55\n",
            encoding="utf-8",
        )
        return {"path": "data/raw.csv", "encoding": "utf-8"}


class _ExecArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    purpose: str = "analyze"


class _FakeExecTool(Tool):
    name: ClassVar[ToolName] = ToolName.PYTHON_EXECUTOR
    description: ClassVar[str] = "Fake exec"
    args_model: ClassVar[type[BaseModel]] = _ExecArgs

    def __init__(self) -> None:
        self.seen_codes: list[str] = []

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, _ExecArgs)
        self.seen_codes.append(args.code)
        return {"code": args.code}


def _setup(
    tmp_path: Path, scenarios: set[ChaosScenario], timeout_s: float = 0.08
) -> tuple[ToolRegistry, FaultInjector, ToolContext, list[TraceEvent]]:
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)
    injector = FaultInjector(scenarios, tracer)
    base = ToolRegistry()
    base.register(_FakeFetchTool())
    base.register(_FakeExecTool())
    wrapped = injector.wrap(base)
    ctx = ToolContext(
        run_dir=tracer.run_dir,
        settings=Settings(tool_timeout_s=timeout_s),
        tracer=tracer,
    )
    return wrapped, injector, ctx, events


def test_chaos_dead_link_fires_once(tmp_path: Path) -> None:
    reg, _, ctx, events = _setup(tmp_path, {ChaosScenario.DEAD_LINK})
    first = reg.call(ToolName.DATASET_FETCH, {"url": "https://x/a.csv"}, ctx)
    second = reg.call(ToolName.DATASET_FETCH, {"url": "https://x/b.csv"}, ctx)
    ctx.tracer.close()

    assert not first.ok
    assert first.error is not None
    assert first.error.kind == ErrorKind.DEAD_LINK
    assert second.ok
    chaos_ev = [e for e in events if e.type == EventType.CHAOS_INJECTED]
    assert len(chaos_ev) == 1
    assert chaos_ev[0].data["scenario"] == "dead_link"


def test_chaos_timeout_fires_once(tmp_path: Path) -> None:
    reg, _, ctx, events = _setup(tmp_path, {ChaosScenario.TIMEOUT}, timeout_s=0.05)
    first = reg.call(ToolName.DATASET_FETCH, {}, ctx)
    second = reg.call(ToolName.DATASET_FETCH, {}, ctx)
    ctx.tracer.close()

    assert not first.ok
    assert first.error is not None
    assert first.error.kind == ErrorKind.TRANSIENT
    assert second.ok
    assert sum(1 for e in events if e.type == EventType.CHAOS_INJECTED) == 1


def test_chaos_bad_encoding_rewrites_latin1_once(tmp_path: Path) -> None:
    reg, _, ctx, events = _setup(tmp_path, {ChaosScenario.BAD_ENCODING})
    first = reg.call(ToolName.DATASET_FETCH, {}, ctx)
    assert first.ok
    raw_bytes = (ctx.run_dir / "data/raw.csv").read_bytes()
    # Latin-1 bytes with accented chars should fail strict UTF-8 decode
    try:
        raw_bytes.decode("utf-8")
        decoded_utf8 = True
    except UnicodeDecodeError:
        decoded_utf8 = False
    assert not decoded_utf8

    second = reg.call(ToolName.DATASET_FETCH, {}, ctx)
    ctx.tracer.close()
    assert second.ok
    content = (ctx.run_dir / "data/raw.csv").read_text(encoding="utf-8")
    assert content.startswith("country,year,value")
    assert sum(1 for e in events if e.type == EventType.CHAOS_INJECTED) == 1


def test_chaos_poisoned_data_nulls_values_once(tmp_path: Path) -> None:
    reg, _, ctx, events = _setup(tmp_path, {ChaosScenario.POISONED_DATA})
    res = reg.call(ToolName.DATASET_FETCH, {}, ctx)
    assert res.ok
    text = (ctx.run_dir / "data/raw.csv").read_text(encoding="utf-8")
    assert "USA,," in text
    assert sum(1 for e in events if e.type == EventType.CHAOS_INJECTED) == 1
    ctx.tracer.close()


def test_chaos_code_bug_mutates_code_once(tmp_path: Path) -> None:
    reg, _, ctx, events = _setup(tmp_path, {ChaosScenario.CODE_BUG})
    first = reg.call(ToolName.PYTHON_EXECUTOR, {"code": "print(1)"}, ctx)
    second = reg.call(ToolName.PYTHON_EXECUTOR, {"code": "print(2)"}, ctx)
    ctx.tracer.close()

    assert first.ok and first.data is not None
    assert "__chaos_nonexistent_column__" in first.data["code"]
    assert second.ok and second.data is not None
    assert "__chaos_nonexistent_column__" not in second.data["code"]
    assert sum(1 for e in events if e.type == EventType.CHAOS_INJECTED) == 1


def test_chaos_ambiguous_goal_transforms_once(tmp_path: Path) -> None:
    _, injector, ctx, events = _setup(tmp_path, {ChaosScenario.AMBIGUOUS_GOAL})
    assert injector.transform_goal("CO2 emissions") == "analyze some data"
    assert injector.transform_goal("CO2 emissions") == "CO2 emissions"
    ctx.tracer.close()
    assert sum(1 for e in events if e.type == EventType.CHAOS_INJECTED) == 1
