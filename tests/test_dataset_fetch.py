"""Tests for agent.tools.dataset_fetch using respx and saved World Bank fixtures."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import httpx
import respx

from agent.config import Settings
from agent.errors import ErrorKind
from agent.schemas import ToolName
from agent.tools.base import ToolContext
from agent.tools.dataset_fetch import DatasetFetchTool
from agent.tools.registry import ToolRegistry
from agent.tracing import Tracer

_FIXTURES = Path(__file__).parent / "fixtures"


def _setup(tmp_path: Path, max_mb: float = 5.0) -> tuple[ToolRegistry, ToolContext]:
    tracer = Tracer.create(tmp_path)
    reg = ToolRegistry()
    reg.register(DatasetFetchTool())
    ctx = ToolContext(
        run_dir=tracer.run_dir,
        settings=Settings(max_download_mb=max_mb),
        tracer=tracer,
    )
    return reg, ctx


@respx.mock
def test_dataset_fetch_happy_path_csv(tmp_path: Path) -> None:
    csv_body = (_FIXTURES / "owid_sample.csv").read_bytes()
    url = "https://ourworldindata.org/grapher/annual-co2.csv"
    respx.get(url).mock(
        return_value=httpx.Response(200, content=csv_body, headers={"content-type": "text/csv"})
    )

    reg, ctx = _setup(tmp_path)
    res = reg.call(
        ToolName.DATASET_FETCH,
        {"url": url, "source": "owid", "format_hint": "csv"},
        ctx,
    )
    ctx.tracer.close()

    assert res.ok and res.data is not None
    assert res.data["path"] == "data/raw.csv"
    assert res.data["format"] == "csv"
    assert res.data["delimiter"] == ","
    assert res.data["rows_estimate"] == 9
    assert (ctx.run_dir / "data/raw.csv").exists()


@respx.mock
def test_dataset_fetch_404_and_429(tmp_path: Path) -> None:
    reg, ctx = _setup(tmp_path)

    respx.get("https://example.test/missing.csv").mock(return_value=httpx.Response(404))
    r404 = reg.call(
        ToolName.DATASET_FETCH,
        {"url": "https://example.test/missing.csv", "source": "data.gov"},
        ctx,
    )
    assert not r404.ok and r404.error is not None
    assert r404.error.kind == ErrorKind.DEAD_LINK

    respx.get("https://example.test/slow.csv").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "12"})
    )
    r429 = reg.call(
        ToolName.DATASET_FETCH,
        {"url": "https://example.test/slow.csv", "source": "data.gov"},
        ctx,
    )
    assert not r429.ok and r429.error is not None
    assert r429.error.kind == ErrorKind.RATE_LIMITED
    assert r429.error.retry_after_s == 12.0
    ctx.tracer.close()


@respx.mock
def test_dataset_fetch_oversize_by_header_and_stream(tmp_path: Path) -> None:
    reg, ctx = _setup(tmp_path, max_mb=0.001)  # ~1 KB cap

    respx.get("https://example.test/big_header.csv").mock(
        return_value=httpx.Response(
            200, content=b"a,b\n1,2\n", headers={"Content-Length": "999999"}
        )
    )
    r1 = reg.call(
        ToolName.DATASET_FETCH,
        {"url": "https://example.test/big_header.csv", "source": "data.gov"},
        ctx,
    )
    assert not r1.ok and r1.error is not None
    assert r1.error.kind == ErrorKind.TOO_LARGE

    respx.get("https://example.test/big_stream.csv").mock(
        return_value=httpx.Response(200, content=b"x,y\n" + b"1,2\n" * 1000)
    )
    r2 = reg.call(
        ToolName.DATASET_FETCH,
        {"url": "https://example.test/big_stream.csv", "source": "data.gov"},
        ctx,
    )
    assert not r2.ok and r2.error is not None
    assert r2.error.kind == ErrorKind.TOO_LARGE
    ctx.tracer.close()


@respx.mock
def test_dataset_fetch_latin1_semicolon_and_html_rejection(tmp_path: Path) -> None:
    reg, ctx = _setup(tmp_path)

    latin1_bytes = "País;Año;Valor\nEspaña;2020;42.5\nMéxico;2021;38.1\n".encode("latin-1")
    respx.get("https://example.test/latin1.csv").mock(
        return_value=httpx.Response(200, content=latin1_bytes)
    )
    r_lat = reg.call(
        ToolName.DATASET_FETCH,
        {"url": "https://example.test/latin1.csv", "source": "data.gov", "format_hint": "csv"},
        ctx,
    )
    assert r_lat.ok and r_lat.data is not None
    assert r_lat.data["encoding"] != "utf-8"
    assert r_lat.data["delimiter"] == ";"

    respx.get("https://example.test/login.csv").mock(
        return_value=httpx.Response(
            200,
            content=b"<!DOCTYPE html><html><body>Login required</body></html>",
            headers={"content-type": "text/html"},
        )
    )
    r_html = reg.call(
        ToolName.DATASET_FETCH,
        {"url": "https://example.test/login.csv", "source": "data.gov", "format_hint": "csv"},
        ctx,
    )
    assert not r_html.ok and r_html.error is not None
    assert r_html.error.kind == ErrorKind.PARSE_ERROR
    ctx.tracer.close()


@respx.mock
def test_dataset_fetch_worldbank_two_page_flatten(tmp_path: Path) -> None:
    wb_sample = json.loads((_FIXTURES / "wb_raw.json").read_text(encoding="utf-8"))
    page1 = [
        {"page": 1, "pages": 2, "per_page": 2, "total": 4},
        wb_sample[1][:2],
    ]
    page2 = [
        {"page": 2, "pages": 2, "per_page": 2, "total": 4},
        wb_sample[1][2:4],
    ]

    respx.get(
        "https://api.worldbank.org/v2/country/all/indicator/SP.POP.TOTL"
        "?format=json&per_page=1000&page=1"
    ).mock(return_value=httpx.Response(200, json=page1))
    respx.get(
        "https://api.worldbank.org/v2/country/all/indicator/SP.POP.TOTL"
        "?format=json&per_page=1000&page=2"
    ).mock(return_value=httpx.Response(200, json=page2))

    reg, ctx = _setup(tmp_path)
    res = reg.call(
        ToolName.DATASET_FETCH,
        {
            "url": "https://api.worldbank.org/v2/country/all/indicator/SP.POP.TOTL?format=json",
            "source": "worldbank",
            "format_hint": "json",
        },
        ctx,
    )
    ctx.tracer.close()

    assert res.ok and res.data is not None
    assert res.data["path"] == "data/raw.csv"
    assert res.data["rows_estimate"] == 4
    lines = (ctx.run_dir / "data/raw.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "indicator_id,indicator,country,country_iso3,year,value"
    assert len(lines) == 5


@respx.mock
def test_dataset_fetch_zip_csv_extraction_and_zip_bomb_guard(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("nested/data.csv", "a,b\n1,2\n3,4\n")
    url = "https://example.test/archive.csv.zip"
    respx.get(url).mock(
        return_value=httpx.Response(
            200, content=buf.getvalue(), headers={"content-type": "application/zip"}
        )
    )

    reg, ctx = _setup(tmp_path, max_mb=1.0)
    res = reg.call(ToolName.DATASET_FETCH, {"url": url, "source": "data.gov"}, ctx)
    assert res.ok and res.data is not None
    assert res.data["format"] == "csv"
    assert res.data["path"] == "data/raw.csv"
    assert res.data["rows_estimate"] == 2

    # Zip bomb protection: compressed is tiny, uncompressed exceeds 0.001 MB (~1 KB)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.csv", "x,y\n" + "1,2\n" * 5000)
    bomb_url = "https://example.test/bomb.zip"
    respx.get(bomb_url).mock(return_value=httpx.Response(200, content=bomb_buf.getvalue()))

    reg_small, ctx_small = _setup(tmp_path / "small", max_mb=0.001)
    r_bomb = reg_small.call(
        ToolName.DATASET_FETCH, {"url": bomb_url, "source": "data.gov"}, ctx_small
    )
    assert not r_bomb.ok and r_bomb.error is not None
    assert r_bomb.error.kind == ErrorKind.TOO_LARGE
    ctx.tracer.close()
    ctx_small.tracer.close()
