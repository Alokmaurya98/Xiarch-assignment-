"""Tests for agent.verifier usability, quality gate, and insight grounding."""

from __future__ import annotations

from agent.executor import ExecutionRecord
from agent.schemas import Insight, VerifierAction
from agent.verifier import Verifier


def _raw_profile(rows: int = 100) -> dict[str, object]:
    return {
        "rows": rows,
        "columns": ["country", "year", "co2", "gdp"],
        "null_pct": {"country": 0.0, "year": 0.0, "co2": 5.0, "gdp": 5.0},
        "numeric_stats": {
            "year": {"min": 2000, "max": 2023, "mean": 2011.5, "std": 6.5},
            "co2": {"min": 1.0, "max": 100.0, "mean": 30.0, "std": 15.0},
            "gdp": {"min": 500.0, "max": 70000.0, "mean": 15000.0, "std": 12000.0},
        },
    }


def test_dataset_usable_detects_few_rows_and_poisoned_nulls() -> None:
    v = Verifier()
    assert v.dataset_usable(_raw_profile(100)).ok

    few = v.dataset_usable(_raw_profile(12))
    assert not few.ok
    assert few.action == VerifierAction.FALLBACK

    poisoned = _raw_profile(100)
    poisoned["null_pct"] = {"country": 0.0, "year": 80.0, "co2": 80.0, "gdp": 80.0}
    dec = v.dataset_usable(poisoned)
    assert not dec.ok
    assert dec.action == VerifierAction.FALLBACK


def test_quality_gate_catches_row_collapse_lost_column_and_all_null() -> None:
    v = Verifier()
    raw = _raw_profile(100)
    clean_ok = _raw_profile(85)
    assert v.quality_gate(raw, clean_ok).ok

    # Row collapse (<50%)
    collapsed = _raw_profile(40)
    d1 = v.quality_gate(raw, collapsed)
    assert not d1.ok and d1.action == VerifierAction.RETRY
    assert any("dropped too many rows" in r for r in d1.reasons)

    # Lost key column
    lost = _raw_profile(85)
    lost["columns"] = ["country", "year", "gdp"]
    d2 = v.quality_gate(raw, lost, analysis_questions=["How did co2 change?"])
    assert not d2.ok and any("co2" in r for r in d2.reasons)

    # All-null column remaining
    all_null = _raw_profile(85)
    all_null["null_pct"] = {"country": 0.0, "year": 0.0, "co2": 100.0, "gdp": 0.0}
    d3 = v.quality_gate(raw, all_null)
    assert not d3.ok and any("all-null" in r for r in d3.reasons)


def test_ground_insights_exact_rounding_hallucination_and_claim_numbers() -> None:
    v = Verifier()
    execs = {
        "E2": ExecutionRecord(
            id="E2",
            purpose="analyze",
            code="...",
            ok=True,
            stdout=(
                "RESULT global_co2_2023=37.48\nRESULT top_emitter=China\nRESULT pct_increase=12.4\n"
            ),
            files=[],
        )
    }

    insights = [
        # Rounded within tolerance (37.48 -> 37.5) and year + small int allowed in claim
        Insight(
            id="I1",
            claim="In 2023, top 3 emitters drove global CO2 to 37.5 billion tonnes.",
            value=37.5,
            unit="Gt",
            evidence_id="E2",
        ),
        # String case-insensitive match
        Insight(
            id="I2",
            claim="The largest single emitter was china.",
            value="china",
            evidence_id="E2",
        ),
        # Hallucinated value
        Insight(
            id="I3",
            claim="Emissions reached 99.9 Gt.",
            value=99.9,
            evidence_id="E2",
        ),
        # Value matches, but claim sneaks in an unsupported number (45.0)
        Insight(
            id="I4",
            claim="Emissions rose 12.4% while coal jumped 45.0%.",
            value=12.4,
            unit="%",
            evidence_id="E2",
        ),
    ]

    checked = v.ground_insights(insights, execs)
    assert [i.grounded for i in checked] == [True, True, False, False]
