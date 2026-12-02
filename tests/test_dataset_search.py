"""Tests for agent.tools.dataset_search using saved fixtures and respx."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from agent.config import Settings
from agent.errors import ErrorKind
from agent.schemas import ToolName
from agent.tools.base import ToolContext
from agent.tools.dataset_search import DatasetSearchTool
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer

_FIXTURES = Path(__file__).parent / "fixtures"


def _setup(tmp_path: Path) -> tuple[ToolRegistry, ToolContext]:
    tracer = Tracer.create(tmp_path)
    reg = ToolRegistry()
    reg.register(DatasetSearchTool())
    ctx = ToolContext(run_dir=tracer.run_dir, settings=Settings(), tracer=tracer)
    return reg, ctx


@respx.mock
def test_dataset_search_parses_datagov_v4_and_ranks_with_owid_wb(tmp_path: Path) -> None:
    sample = json.loads((_FIXTURES / "datagov_v4_sample.json").read_text(encoding="utf-8"))
    respx.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
        return_value=httpx.Response(200, json=sample)
    )

    reg, ctx = _setup(tmp_path)
    res = reg.call(ToolName.DATASET_SEARCH, {"query": "co2 emissions", "max_results": 8}, ctx)
    ctx.tracer.close()

    assert res.ok and res.data is not None
    cands = res.data["candidates"]
    assert len(cands) >= 3
    sources = {c["source"] for c in cands}
    assert "owid" in sources
    assert "data.gov" in sources
    # Verify non-CSV HTML distributions were filtered out
    assert all(not c["url"].endswith("ORNLDAAC/1205") for c in cands)


@respx.mock
def test_dataset_search_parses_ckan_envelope_fixture(tmp_path: Path) -> None:
    ckan = json.loads((_FIXTURES / "ckan_sample.json").read_text(encoding="utf-8"))
    respx.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
        return_value=httpx.Response(200, json=ckan)
    )

    reg, ctx = _setup(tmp_path)
    res = reg.call(
        ToolName.DATASET_SEARCH,
        {"query": "co2 state", "sources": ["data.gov"]},
        ctx,
    )
    ctx.tracer.close()

    assert res.ok and res.data is not None
    assert len(res.data["candidates"]) == 1
    assert res.data["candidates"][0]["format"] == "csv"
    assert res.data["candidates"][0]["url"] == "https://example.gov/data/co2_by_state.csv"


@respx.mock
def test_dataset_search_partial_source_failure_still_succeeds(tmp_path: Path) -> None:
    respx.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
        return_value=httpx.Response(500, text="Internal Server Error")
    )

    reg, ctx = _setup(tmp_path)
    res = reg.call(ToolName.DATASET_SEARCH, {"query": "life expectancy gdp"}, ctx)
    ctx.tracer.close()

    assert res.ok and res.data is not None
    assert "data.gov" in res.data["source_errors"]
    assert len(res.data["candidates"]) >= 2


@respx.mock
def test_dataset_search_all_sources_failing_raises_transient(tmp_path: Path) -> None:
    respx.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
        return_value=httpx.Response(503)
    )

    reg, ctx = _setup(tmp_path)
    res = reg.call(
        ToolName.DATASET_SEARCH,
        {"query": "co2", "sources": ["data.gov"]},
        ctx,
    )
    ctx.tracer.close()

    assert not res.ok and res.error is not None
    assert res.error.kind == ErrorKind.TRANSIENT


@respx.mock
def test_dataset_search_zero_candidates_raises_tool_output_invalid(tmp_path: Path) -> None:
    respx.get("https://api.gsa.gov/technology/datagov/v4/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )

    reg, ctx = _setup(tmp_path)
    res = reg.call(
        ToolName.DATASET_SEARCH,
        {"query": "zzzznonexistenttopicxyz"},
        ctx,
    )
    ctx.tracer.close()

    assert not res.ok and res.error is not None
    assert res.error.kind == ErrorKind.TOOL_OUTPUT_INVALID


@pytest.mark.parametrize("query", ["population growth", "gdp per capita"])
@respx.mock
def test_dataset_search_worldbank_candidate_construction(tmp_path: Path, query: str) -> None:
    reg, ctx = _setup(tmp_path)
    res = reg.call(
        ToolName.DATASET_SEARCH,
        {"query": query, "sources": ["worldbank"]},
        ctx,
    )
    ctx.tracer.close()

    assert res.ok and res.data is not None
    cands = res.data["candidates"]
    assert len(cands) >= 1
    assert cands[0]["source"] == "worldbank"
    assert "api.worldbank.org" in cands[0]["url"]
