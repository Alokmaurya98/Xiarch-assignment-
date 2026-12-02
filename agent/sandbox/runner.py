"""Subprocess runner for sandboxed Python execution.

WARNING: Runs generated code in an isolated `python -I` subprocess with scrubbed
environment variables, timeout, and resource limits (POSIX rlimits or Windows
Job Object memory limit). This is NOT a kernel-level security boundary.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_logger = logging.getLogger(__name__)
_WARNED_WINDOWS_LIMITS = False

_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000800
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFO = 9


@dataclass(frozen=True)
class RunOutput:
    """Captured output and file artifacts from one sandboxed Python execution."""

    execution_id: str
    returncode: int
    stdout: str
    stderr_tail: str
    files: list[str]
    duration_ms: float
    timed_out: bool = False


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobBasicLimitInfo(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JobExtendedLimitInfo(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInfo),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_windows_job(max_memory_mb: int) -> Any | None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    try:
        from ctypes import wintypes

        k32 = windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        limit_bytes = max_memory_mb * 1024 * 1024
        ext = _JobExtendedLimitInfo()
        ext.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_JOB_MEMORY
            | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        ext.ProcessMemoryLimit = limit_bytes
        ext.JobMemoryLimit = limit_bytes
        ok_set = k32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFO,
            ctypes.byref(ext),
            ctypes.sizeof(ext),
        )
        if not ok_set:
            k32.CloseHandle(job)
            return None
        return (k32, job)
    except Exception:
        return None


def _assign_windows_job(win_job: Any, proc: subprocess.Popen[str]) -> bool:
    handle = getattr(proc, "_handle", None)
    if win_job is None or handle is None:
        return False
    k32, job = win_job
    try:
        return bool(k32.AssignProcessToJobObject(job, int(handle)))
    except Exception:
        return False


def _scrubbed_env(run_dir: Path) -> dict[str, str]:
    keep_keys = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "HOME")
    env: dict[str, str] = {}
    for key in keep_keys:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    mpl_dir = run_dir / "exec" / ".mplconfig"
    mpl_dir.mkdir(parents=True, exist_ok=True)
    env["MPLBACKEND"] = "Agg"
    env["MPLCONFIGDIR"] = str(mpl_dir)
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _snapshot_artifacts(run_dir: Path) -> dict[str, float]:
    out: dict[str, float] = {}
    for folder in ("data", "charts"):
        root = run_dir / folder
        if not root.exists():
            continue
        for item in root.rglob("*"):
            if item.is_file():
                rel = item.relative_to(run_dir).as_posix()
                out[rel] = item.stat().st_mtime_ns
    return out


def _tail_lines(text: str, max_lines: int = 40) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "\n".join(lines[-max_lines:])


def run(
    code: str,
    run_dir: Path,
    timeout_s: float = 30.0,
    *,
    execution_id: str = "E1",
    max_memory_mb: int = 768,
) -> RunOutput:
    """Execute Python code in an isolated subprocess under run_dir."""
    global _WARNED_WINDOWS_LIMITS

    run_dir = run_dir.resolve()
    exec_dir = run_dir / "exec"
    exec_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "data").mkdir(parents=True, exist_ok=True)
    (run_dir / "charts").mkdir(parents=True, exist_ok=True)

    script_path = (exec_dir / f"{execution_id}.py").resolve()
    script_path.write_text(code, encoding="utf-8")

    before = _snapshot_artifacts(run_dir)
    env = _scrubbed_env(run_dir)

    preexec_fn = None
    if os.name == "posix":
        import importlib

        res_mod: Any = importlib.import_module("resource")
        mem_bytes = max_memory_mb * 1024 * 1024
        cpu_limit = max(1, int(timeout_s) + 1)

        def _apply_rlimits() -> None:
            res_mod.setrlimit(res_mod.RLIMIT_CPU, (cpu_limit, cpu_limit))
            res_mod.setrlimit(res_mod.RLIMIT_AS, (mem_bytes, mem_bytes))

        preexec_fn = _apply_rlimits
    elif not _WARNED_WINDOWS_LIMITS:
        _WARNED_WINDOWS_LIMITS = True
        _logger.warning(
            "POSIX resource.setrlimit is unavailable on Windows; "
            "using Windows Job Object memory cap (%d MB) and timeout.",
            max_memory_mb,
        )

    win_job = _create_windows_job(max_memory_mb) if os.name == "nt" else None
    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-I", str(script_path)],
        cwd=str(run_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        preexec_fn=preexec_fn,
    )

    if win_job is not None:
        _assign_windows_job(win_job, proc)
    timed_out = False
    stdout_str = ""
    stderr_str = ""

    try:
        stdout_str, stderr_str = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        if win_job is not None:
            k32, job = win_job
            k32.TerminateJobObject(job, 1)
        proc.kill()
        stdout_str, stderr_str = proc.communicate()
    finally:
        if win_job is not None:
            k32, job = win_job
            k32.CloseHandle(job)

    duration_ms = round((time.monotonic() - started) * 1000.0, 2)
    returncode = proc.returncode if proc.returncode is not None else -1

    after = _snapshot_artifacts(run_dir)
    created_or_updated = sorted(
        rel for rel, mtime in after.items() if rel not in before or before[rel] != mtime
    )

    return RunOutput(
        execution_id=execution_id,
        returncode=returncode,
        stdout=stdout_str,
        stderr_tail=_tail_lines(stderr_str, 40),
        files=created_or_updated,
        duration_ms=duration_ms,
        timed_out=timed_out,
    )
