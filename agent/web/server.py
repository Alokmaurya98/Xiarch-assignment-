"""FastAPI backend with SSE trace tailing, run management, and safe artifact serving."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from agent.app import execute_run
from agent.chaos import ChaosScenario
from agent.config import Settings
from agent.schemas import EventType, TraceEvent
from agent.tracing import new_run_id

_STATIC_DIR = Path(__file__).parent / "static"
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class StartRunRequest(BaseModel):
    """Payload for POST /api/runs."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1)
    chaos: list[str] = Field(default_factory=list)
    model: str | None = None


RunDispatcher = Callable[[str, set[ChaosScenario], Settings, str], None]


def _default_dispatcher(
    goal: str,
    chaos: set[ChaosScenario],
    settings: Settings,
    run_id: str,
) -> None:
    execute_run(goal, chaos=chaos, settings=settings, run_id=run_id)


def _validate_run_id(run_id: str) -> str:
    if not _RUN_ID_RE.match(run_id):
        raise HTTPException(status_code=400, detail="Invalid run_id.")
    return run_id


def _read_run_summary(run_dir: Path) -> dict[str, Any] | None:
    trace_path = run_dir / "trace.jsonl"
    if not trace_path.exists():
        return None
    goal = ""
    status = "running"
    started_at = ""
    for line in trace_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            ev = TraceEvent.model_validate_json(line)
        except ValueError:
            continue
        if not started_at:
            started_at = ev.ts.isoformat()
        if ev.type == EventType.RUN_STARTED and not goal:
            goal = str(ev.data.get("goal", ""))
        elif ev.type == EventType.RUN_FINISHED:
            status = str(ev.data.get("status", "completed"))
    return {
        "run_id": run_dir.name,
        "goal": goal or "(initializing)",
        "status": status,
        "started_at": started_at,
    }


def create_app(
    *,
    settings: Settings | None = None,
    dispatcher: RunDispatcher | None = None,
) -> FastAPI:
    """Build a configured FastAPI application instance."""
    base_settings = settings or Settings.from_env()
    run_fn = dispatcher or _default_dispatcher
    lock = threading.Lock()
    active_thread: dict[str, threading.Thread | None] = {"thread": None}

    web_app = FastAPI(title="Autonomous Data Analyst Agent")

    @web_app.get("/", response_class=HTMLResponse)
    def index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html")

    @web_app.get("/static/{asset}")
    def static_asset(asset: str) -> FileResponse:
        if "/" in asset or "\\" in asset or ".." in asset:
            raise HTTPException(status_code=403, detail="Forbidden asset path.")
        target = (_STATIC_DIR / asset).resolve()
        if _STATIC_DIR.resolve() not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="Asset not found.")
        return FileResponse(target)

    @web_app.post("/api/runs")
    def start_run(req: StartRunRequest) -> JSONResponse:
        try:
            scenarios = {ChaosScenario(c) for c in req.chaos if c.strip()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid chaos scenario: {exc}") from exc

        run_settings = base_settings
        if req.model and req.model.strip():
            run_settings = base_settings.model_copy(update={"llm_model": req.model.strip()})

        with lock:
            cur = active_thread["thread"]
            if cur is not None and cur.is_alive():
                raise HTTPException(status_code=409, detail="A run is already in progress.")

            rid = new_run_id()
            (run_settings.runs_dir / rid).mkdir(parents=True, exist_ok=True)

            def _worker() -> None:
                try:
                    run_fn(req.goal, scenarios, run_settings, rid)
                finally:
                    with lock:
                        active_thread["thread"] = None

            t = threading.Thread(target=_worker, daemon=True, name=f"run-{rid}")
            active_thread["thread"] = t
            t.start()

        return JSONResponse({"run_id": rid}, status_code=202)

    @web_app.get("/api/runs")
    def list_runs() -> list[dict[str, Any]]:
        runs_dir = base_settings.runs_dir
        if not runs_dir.exists():
            return []
        items: list[dict[str, Any]] = []
        for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name, reverse=True):
            if entry.is_dir():
                summary = _read_run_summary(entry)
                if summary is not None:
                    items.append(summary)
        return items

    @web_app.get("/api/runs/{run_id}/events")
    async def stream_events(run_id: str) -> StreamingResponse:
        rid = _validate_run_id(run_id)
        run_dir = base_settings.runs_dir / rid
        if not run_dir.exists():
            raise HTTPException(status_code=404, detail="Run not found.")
        trace_path = run_dir / "trace.jsonl"

        async def _event_stream() -> AsyncIterator[str]:
            pos = 0
            idle_polls = 0
            while idle_polls < 1500:  # up to ~5 minutes idle safety
                if trace_path.exists():
                    with trace_path.open("r", encoding="utf-8", errors="replace") as fh:
                        fh.seek(pos)
                        lines = fh.readlines()
                        pos = fh.tell()
                    if lines:
                        idle_polls = 0
                        for raw_line in lines:
                            line = raw_line.strip()
                            if not line:
                                continue
                            yield f"event: trace\ndata: {line}\n\n"
                            try:
                                ev = TraceEvent.model_validate_json(line)
                                if ev.type == EventType.RUN_FINISHED:
                                    yield "event: done\ndata: {}\n\n"
                                    return
                            except ValueError:
                                pass
                        continue
                idle_polls += 1
                await asyncio.sleep(0.2)
            yield "event: done\ndata: {}\n\n"

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @web_app.get("/api/runs/{run_id}/report")
    def get_report(run_id: str) -> JSONResponse:
        rid = _validate_run_id(run_id)
        report_path = base_settings.runs_dir / rid / "report.json"
        if not report_path.exists():
            raise HTTPException(status_code=404, detail="Report not available yet.")
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        return JSONResponse(payload)

    @web_app.get("/runs/{run_id}/{file_path:path}")
    def serve_run_artifact(run_id: str, file_path: str) -> FileResponse:
        rid = _validate_run_id(run_id)
        if ".." in file_path.replace("\\", "/").split("/"):
            raise HTTPException(status_code=403, detail="Path traversal is forbidden.")
        run_root = (base_settings.runs_dir / rid).resolve()
        target = (run_root / file_path).resolve()
        if run_root not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="Artifact not found.")
        return FileResponse(target)

    return web_app


app = create_app()
