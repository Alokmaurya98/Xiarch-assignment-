"""Tests for agent.tracing Tracer and run ID generation."""

from __future__ import annotations

import re
from pathlib import Path

from agent.schemas import EventType, TraceEvent
from agent.tracing import Tracer, new_run_id


def test_new_run_id_format() -> None:
    rid = new_run_id()
    assert re.match(r"^\d{8}-\d{6}-[0-9a-f]{4}$", rid)


def test_tracer_emits_sequential_events_and_round_trips(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    seen: list[TraceEvent] = []
    tracer.subscribe(seen.append)

    e1 = tracer.emit(EventType.RUN_STARTED, goal="CO2 trends")
    e2 = tracer.emit(EventType.STEP_STARTED, step_id="S1", title="Interpret goal")
    e3 = tracer.emit(EventType.RUN_FINISHED, status="completed")
    tracer.close()

    assert [e1.seq, e2.seq, e3.seq] == [1, 2, 3]
    assert [e.type for e in seen] == [
        EventType.RUN_STARTED,
        EventType.STEP_STARTED,
        EventType.RUN_FINISHED,
    ]

    lines = (tracer.run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    parsed = [TraceEvent.model_validate_json(line) for line in lines]
    assert parsed[0].data["goal"] == "CO2 trends"
    assert parsed[1].step_id == "S1"
    assert parsed[2].seq == 3


def test_tracer_swallows_subscriber_exceptions(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)

    def bad_sub(_ev: TraceEvent) -> None:
        raise RuntimeError("subscriber crashed")

    good_events: list[int] = []
    tracer.subscribe(bad_sub)
    tracer.subscribe(lambda ev: good_events.append(ev.seq))

    ev = tracer.emit(EventType.PLAN_CREATED, steps=3)
    tracer.close()

    assert ev.seq == 1
    assert good_events == [1]
