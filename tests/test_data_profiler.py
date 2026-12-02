"""Tests for agent.tools.data_profiler quality flags and JSON-safe summaries."""

from __future__ import annotations

import json
from pathlib import Path

from agent.config import Settings
from agent.errors import ErrorKind
from agent.schemas import ToolName
from agent.tools.base import ToolContext
from agent.tools.data_profiler import DataProfilerTool
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


def _setup(tmp_path: Path) -> tuple[ToolRegistry, ToolContext]:
    tracer = Tracer.create(tmp_path)
    reg = ToolRegistry()
    reg.register(DataProfilerTool())
    ctx = ToolContext(run_dir=tracer.run_dir, settings=Settings(), tracer=tracer)
    return reg, ctx


def test_data_profiler_emits_all_quality_flag_codes(tmp_path: Path) -> None:
    reg, ctx = _setup(tmp_path)
    data_dir = ctx.run_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # 10 rows (< 30 -> too_few_rows), 2 identical rows (20% > 5% -> duplicate_rows),
    # all_null, high_null (>60%), const_col, mixed_col, year
    rows = [
        "year,all_null,high_null,const_col,mixed_col,metric",
        "2020,,1,same,10,100.5",
        "2020,,1,same,10,100.5",  # duplicate
        "2021,,2,same,20,200.0",
        "2022,,,same,unknown,300.0",
        "2023,,,same,40,400.0",
        "2024,,,same,50,500.0",
        "2025,,,same,60,600.0",
        "2026,,,same,70,700.0",
        "2027,,,same,80,800.0",
        "2028,,,same,90,900.0",
    ]
    (data_dir / "messy.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    res = reg.call(ToolName.DATA_PROFILER, {"path": "data/messy.csv"}, ctx)
    ctx.tracer.close()

    assert res.ok and res.data is not None
    # Verify output is strictly JSON-serializable (no NaN/inf/numpy scalars)
    dumped = json.dumps(res.data, allow_nan=False)
    assert len(dumped) > 0

    codes = {flag["code"] for flag in res.data["quality_flags"]}
    expected = {
        "all_null_column",
        "high_null_column",
        "too_few_rows",
        "duplicate_rows",
        "constant_column",
        "mixed_types",
    }
    assert codes == expected
    assert res.data["year_range"] == [2020, 2028]
    assert res.data["numeric_stats"]["metric"]["min"] == 100.5


def test_data_profiler_rejects_traversal_and_missing_file(tmp_path: Path) -> None:
    reg, ctx = _setup(tmp_path)

    esc = reg.call(ToolName.DATA_PROFILER, {"path": "../secret.csv"}, ctx)
    assert not esc.ok and esc.error is not None
    assert esc.error.kind == ErrorKind.BAD_INPUT

    missing = reg.call(ToolName.DATA_PROFILER, {"path": "data/nope.csv"}, ctx)
    assert not missing.ok and missing.error is not None
    assert missing.error.kind == ErrorKind.BAD_INPUT
    ctx.tracer.close()
