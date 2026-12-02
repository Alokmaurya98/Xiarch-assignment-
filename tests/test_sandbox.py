"""Tests for sandbox AST guard, runner isolation, resource limits, and python_executor."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent.config import Settings
from agent.errors import CodeError, ErrorKind, SandboxViolationError
from agent.sandbox import ast_guard, runner
from agent.schemas import ToolName
from agent.tools.base import ToolContext
from agent.tools.python_executor import PythonExecutorTool
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer


@pytest.mark.parametrize(
    "bad_code",
    [
        "import os\nos.listdir('.')",
        "import subprocess\nsubprocess.run(['echo', 'hi'])",
        "import socket",
        "import requests",
        "import httpx",
        "import urllib.request",
        "import ctypes",
        "import sys",
        "import shutil",
        "import pathlib",
        "from os import path",
        "eval('1+1')",
        "exec('x=1')",
        "compile('x=1', '<x>', 'exec')",
        "__import__('os')",
        "open('/etc/passwd', 'r')",
        "open('../secret.txt', 'r')",
        "open('outside.txt', 'w')",
        "open('data/../evil.txt', 'w')",
    ],
)
def test_ast_guard_blocks_unsafe_patterns(bad_code: str) -> None:
    with pytest.raises(SandboxViolationError) as exc:
        ast_guard.check(bad_code)
    assert len(exc.value.message) > 10


def test_ast_guard_allows_safe_data_science_code() -> None:
    safe_code = """
import math
import json
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from scipy import stats

with open("data/clean.csv", "w", encoding="utf-8") as f:
    f.write("a,b\\n1,2\\n")
"""
    ast_guard.check(safe_code)


def test_ast_guard_syntax_error_raises_code_error() -> None:
    with pytest.raises(CodeError):
        ast_guard.check("def broken(: pass")


def test_runner_infinite_loop_times_out(tmp_path: Path) -> None:
    out = runner.run("while True:\n    pass\n", tmp_path, timeout_s=0.3, execution_id="E1")
    assert out.timed_out is True


def test_runner_handles_relative_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    out = runner.run("print('rel_ok')", Path("rel_runs/r1"), timeout_s=5.0, execution_id="E1")
    assert out.returncode == 0, out.stderr_tail
    assert "rel_ok" in out.stdout


def test_runner_memory_bomb_killed(tmp_path: Path) -> None:
    # Allocate and touch ~400 MB so it exceeds max_memory_mb=128 and gets killed
    code = """
import time
chunks = []
for _ in range(40):
    chunks.append(b"x" * (10 * 1024 * 1024))
    time.sleep(0.02)
print("survived")
"""
    out = runner.run(
        code,
        tmp_path,
        timeout_s=5.0,
        execution_id="E1",
        max_memory_mb=128,
    )
    assert out.returncode != 0
    assert "survived" not in out.stdout


def test_runner_scrubs_secrets_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_LLM_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-do-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai-do-not-leak")

    code = """
import json
# Use builtins/matplotlib/pandas? Note os is blocked by AST guard, so test runner directly.
"""
    # Test runner directly with os.environ dump (bypassing ast_guard) to prove runner scrubs env
    env_code = "import os, json\nprint(json.dumps(dict(os.environ)))\n"
    out = runner.run(env_code, tmp_path, timeout_s=5.0, execution_id="E1")
    assert out.returncode == 0, out.stderr_tail
    assert "sk-secret-do-not-leak" not in out.stdout
    assert "sk-ant-do-not-leak" not in out.stdout
    assert "sk-oai-do-not-leak" not in out.stdout
    assert "AGENT_LLM_API_KEY" not in out.stdout
    assert os.environ["AGENT_LLM_API_KEY"] == "sk-secret-do-not-leak"
    _ = code


def test_python_executor_writes_chart_and_surfaces_traceback(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    reg = ToolRegistry()
    reg.register(PythonExecutorTool())
    ctx = ToolContext(run_dir=tracer.run_dir, settings=Settings(), tracer=tracer)

    chart_code = """
import matplotlib.pyplot as plt
plt.figure()
plt.plot([1, 2, 3], [2, 4, 6])
plt.title("Test")
plt.savefig("charts/test_plot.png")
print("RESULT slope=2.0")
print("CHART: charts/test_plot.png | linear line")
"""
    res = reg.call(
        ToolName.PYTHON_EXECUTOR,
        {"code": chart_code, "purpose": "chart"},
        ctx,
    )
    assert res.ok and res.data is not None
    assert res.data["execution_id"] == "E1"
    assert "charts/test_plot.png" in res.data["files"]
    assert (ctx.run_dir / "charts/test_plot.png").exists()
    assert (ctx.run_dir / "exec/E1.py").exists()
    assert (ctx.run_dir / "exec/E1.out.txt").exists()

    bad_res = reg.call(
        ToolName.PYTHON_EXECUTOR,
        {"code": "d = {'a': 1}\nprint(d['missing_col'])\n", "purpose": "analyze"},
        ctx,
    )
    assert not bad_res.ok and bad_res.error is not None
    assert bad_res.error.kind == ErrorKind.CODE_ERROR
    assert "KeyError" in bad_res.error.details["traceback"]

    viol_res = reg.call(
        ToolName.PYTHON_EXECUTOR,
        {"code": "import subprocess\n", "purpose": "clean"},
        ctx,
    )
    assert not viol_res.ok and viol_res.error is not None
    assert viol_res.error.kind == ErrorKind.SANDBOX_VIOLATION
    ctx.tracer.close()
