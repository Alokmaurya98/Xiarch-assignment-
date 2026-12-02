"""Tests for agent.web.server FastAPI endpoints, SSE tailing, 409 busy guard, and security."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from agent.config import Settings
from agent.schemas import EventType, RunStatus
from agent.tracing import Tracer
from agent.web.server import create_app


def test_web_post_runs_and_409_when_busy(tmp_path: Path) -> None:
    gate = threading.Event()
    started = threading.Event()

    def _blocking_runner(goal: str, chaos: set[object], settings: Settings, run_id: str) -> None:
        started.set()
        gate.wait(timeout=3.0)

    app = create_app(settings=Settings(runs_dir=tmp_path), dispatcher=_blocking_runner)
    client = TestClient(app)

    r1 = client.post("/api/runs", json={"goal": "CO2 trends", "chaos": ["dead_link"]})
    assert r1.status_code == 202
    assert "run_id" in r1.json()
    assert started.wait(timeout=2.0)

    r2 = client.post("/api/runs", json={"goal": "Second run", "chaos": []})
    assert r2.status_code == 409

    gate.set()


def test_web_sse_streams_prepared_trace_and_ends_done(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path, run_id="20261202-010203-aaaa")
    tracer.emit(EventType.RUN_STARTED, goal="CO2 emissions")
    tracer.emit(EventType.CHAOS_INJECTED, scenario="dead_link", detail="404")
    tracer.emit(EventType.RUN_FINISHED, status=RunStatus.COMPLETED.value)
    tracer.close()

    app = create_app(settings=Settings(runs_dir=tmp_path))
    client = TestClient(app)

    with client.stream("GET", "/api/runs/20261202-010203-aaaa/events") as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())

    assert "event: trace" in body
    assert "CHAOS_INJECTED" in body
    assert "event: done" in body

    runs_list = client.get("/api/runs").json()
    assert len(runs_list) == 1
    assert runs_list[0]["run_id"] == "20261202-010203-aaaa"
    assert runs_list[0]["status"] == "completed"


def test_web_report_404_and_path_traversal_blocked(tmp_path: Path) -> None:
    run_dir = tmp_path / "20261202-010203-bbbb"
    run_dir.mkdir(parents=True)
    (tmp_path / "secret.txt").write_text("top-secret", encoding="utf-8")
    (run_dir / "report.md").write_text("# Report", encoding="utf-8")

    app = create_app(settings=Settings(runs_dir=tmp_path))
    client = TestClient(app)

    assert client.get("/api/runs/20261202-010203-bbbb/report").status_code == 404
    assert client.get("/runs/20261202-010203-bbbb/report.md").status_code == 200
    # Attempt traversal
    trav = client.get("/runs/20261202-010203-bbbb/%2e%2e/secret.txt")
    assert trav.status_code in (400, 403, 404)
    _ = time.sleep
