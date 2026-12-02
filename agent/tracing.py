"""Append-only JSONL event tracer for run observability and replay."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from agent.schemas import EventType, TraceEvent


def new_run_id() -> str:
    """Generate a sortable unique run id formatted as YYYYMMDD-HHMMSS-xxxx."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    suffix = secrets.token_hex(2)
    return f"{stamp}-{suffix}"


class Tracer:
    """Thread-safe JSONL event writer with live subscriber callbacks."""

    def __init__(self, run_id: str, run_dir: Path, handle: IO[str]) -> None:
        self.run_id = run_id
        self.run_dir = run_dir
        self._handle = handle
        self._seq = 0
        self._lock = threading.Lock()
        self._subscribers: list[Callable[[TraceEvent], None]] = []
        self._closed = False

    @classmethod
    def create(cls, runs_dir: Path, *, run_id: str | None = None) -> Tracer:
        """Create runs/<run_id>/ directory and open trace.jsonl for writing."""
        rid = run_id or new_run_id()
        run_dir = runs_dir / rid
        run_dir.mkdir(parents=True, exist_ok=True)
        trace_path = run_dir / "trace.jsonl"
        handle = trace_path.open("a", encoding="utf-8")
        return cls(run_id=rid, run_dir=run_dir, handle=handle)

    def subscribe(self, fn: Callable[[TraceEvent], None]) -> None:
        """Register a synchronous callback invoked on each emitted TraceEvent."""
        with self._lock:
            self._subscribers.append(fn)

    def emit(
        self,
        type: EventType,
        *,
        step_id: str | None = None,
        **data: Any,
    ) -> TraceEvent:
        """Append one TraceEvent to trace.jsonl, flush, and notify subscribers."""
        with self._lock:
            if self._closed:
                raise RuntimeError("Cannot emit to a closed Tracer.")
            self._seq += 1
            event = TraceEvent(
                run_id=self.run_id,
                seq=self._seq,
                ts=datetime.now(UTC),
                type=type,
                step_id=step_id,
                data=dict(data),
            )
            self._handle.write(event.model_dump_json() + "\n")
            self._handle.flush()
            subscribers = list(self._subscribers)

        for fn in subscribers:
            try:
                fn(event)
            except Exception:
                # A failing UI or console subscriber must never break an agent run.
                pass
        return event

    def close(self) -> None:
        """Flush and close the underlying trace.jsonl file."""
        with self._lock:
            if not self._closed:
                self._handle.flush()
                self._handle.close()
                self._closed = True
