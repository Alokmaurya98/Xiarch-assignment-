"""Live and catalog-backed public dataset search tool."""

from __future__ import annotations

from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent.errors import ToolOutputInvalidError, TransientError
from agent.schemas import DatasetCandidate, ToolName
from agent.tools.base import Tool, ToolContext
from agent.tools.catalogs import OWID_CATALOG, WORLD_BANK_CATALOG, match_catalog, tokenize

_DATAGOV_V4_URL = "https://api.gsa.gov/technology/datagov/v4/search"
_USER_AGENT = "DataAnalystAgent/0.1 (autonomous-data-analyst; educational-project)"

_FORMAT_SCORE: dict[str, float] = {
    "csv": 3.0,
    "json": 2.0,
    "xlsx": 1.5,
    "xls": 1.0,
    "zip": 0.5,
}
_SKIP_FORMATS = {"html", "pdf", "png", "jpg", "jpeg", "iso", "bin", "xml", "api"}


def _default_sources() -> list[Literal["data.gov", "worldbank", "owid"]]:
    return ["data.gov", "worldbank", "owid"]


class DatasetSearchArgs(BaseModel):
    """Arguments for dataset_search."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2)
    max_results: int = Field(default=8, ge=1, le=20)
    sources: list[Literal["data.gov", "worldbank", "owid"]] = Field(
        default_factory=_default_sources
    )


def _normalize_format(raw_fmt: str | None, url: str) -> str:
    fmt = (raw_fmt or "").strip().lower()
    if fmt in {"csv", "text/csv"}:
        return "csv"
    if fmt in {"json", "application/json"}:
        return "json"
    if fmt in {"xlsx", "xls", "zip"}:
        return fmt
    lower_url = url.lower().split("?", 1)[0]
    if lower_url.endswith(".csv.zip"):
        return "zip"
    if lower_url.endswith(".csv"):
        return "csv"
    if lower_url.endswith(".json"):
        return "json"
    if lower_url.endswith(".xlsx"):
        return "xlsx"
    if lower_url.endswith(".zip"):
        return "zip"
    return fmt or "other"


def _is_valid_http_url(url: str) -> bool:
    if not (url.startswith("http://") or url.startswith("https://")):
        return False
    if "YOUR_API_KEY_HERE" in url:
        return False
    return True


def _score_candidate(query: str, title: str, description: str, fmt: str, source: str) -> float:
    q_tokens = tokenize(query)
    haystack = tokenize(title) | tokenize(description)
    overlap = len(q_tokens & haystack)
    coverage = (overlap / len(q_tokens)) if q_tokens else 0.0
    fmt_bonus = _FORMAT_SCORE.get(fmt, 0.0)
    src_bonus = {"owid": 0.5, "worldbank": 0.4, "data.gov": 0.2}.get(source, 0.0)
    return round(coverage * 10.0 + fmt_bonus + src_bonus, 3)


def _parse_datagov_payload(payload: dict[str, Any], query: str) -> list[DatasetCandidate]:
    """Parse both Data.gov v4 search payloads and legacy CKAN package_search envelopes."""
    candidates: list[DatasetCandidate] = []

    if isinstance(payload.get("results"), list):
        items = payload["results"]
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            desc = str(item.get("description") or "").strip()
            raw_dcat = item.get("dcat")
            dcat: dict[str, Any] = raw_dcat if isinstance(raw_dcat, dict) else {}
            license_str = dcat.get("license")
            updated_at = dcat.get("modified") or item.get("last_harvested_date")
            raw_dists = dcat.get("distribution")
            dists: list[Any] = raw_dists if isinstance(raw_dists, list) else []

            best_cand: DatasetCandidate | None = None
            for dist in dists:
                if not isinstance(dist, dict):
                    continue
                url = str(dist.get("downloadURL") or dist.get("accessURL") or "").strip()
                if not _is_valid_http_url(url):
                    continue
                fmt = _normalize_format(dist.get("format"), url)
                if fmt in _SKIP_FORMATS:
                    continue
                if fmt == "zip":
                    dist_text = (
                        f"{dist.get('title', '')} {dist.get('description', '')} {url}"
                    ).lower()
                    if "csv" not in dist_text:
                        continue
                score = _score_candidate(query, title, desc, fmt, "data.gov")
                cand = DatasetCandidate(
                    source="data.gov",
                    title=title,
                    url=url,
                    format=fmt,
                    description=desc[:400],
                    license=str(license_str) if license_str else None,
                    updated_at=str(updated_at) if updated_at else None,
                    score=score,
                    metadata={"identifier": item.get("identifier")},
                )
                if best_cand is None or cand.score > best_cand.score:
                    best_cand = cand
            if best_cand is not None:
                candidates.append(best_cand)
        return candidates

    # Legacy CKAN envelope fallback: {"success": true, "result": {"results": [...]}}
    result_obj = payload.get("result")
    if payload.get("success") and isinstance(result_obj, dict):
        items = result_obj.get("results", [])
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                desc = str(item.get("notes") or "").strip()
                license_str = item.get("license_title")
                updated_at = item.get("metadata_modified")
                raw_res = item.get("resources")
                resources: list[Any] = raw_res if isinstance(raw_res, list) else []

                best_cand = None
                for res in resources:
                    if not isinstance(res, dict):
                        continue
                    url = str(res.get("url") or "").strip()
                    if not _is_valid_http_url(url):
                        continue
                    fmt = _normalize_format(res.get("format"), url)
                    if fmt in _SKIP_FORMATS:
                        continue
                    if fmt == "zip":
                        res_text = f"{res.get('name', '')} {url}".lower()
                        if "csv" not in res_text:
                            continue
                    score = _score_candidate(query, title, desc, fmt, "data.gov")
                    cand = DatasetCandidate(
                        source="data.gov",
                        title=title,
                        url=url,
                        format=fmt,
                        description=desc[:400],
                        license=str(license_str) if license_str else None,
                        updated_at=str(updated_at) if updated_at else None,
                        score=score,
                        metadata={"resource_name": res.get("name")},
                    )
                    if best_cand is None or cand.score > best_cand.score:
                        best_cand = cand
                if best_cand is not None:
                    candidates.append(best_cand)
    return candidates


class DatasetSearchTool(Tool):
    """Searches data.gov, World Bank, and Our World in Data for tabular datasets."""

    name: ClassVar[ToolName] = ToolName.DATASET_SEARCH
    description: ClassVar[str] = (
        "Search public datasets across data.gov, worldbank, and owid for a keyword query."
    )
    args_model: ClassVar[type[BaseModel]] = DatasetSearchArgs

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _query_datagov(self, query: str, timeout_s: float) -> list[DatasetCandidate]:
        with httpx.Client(timeout=timeout_s, transport=self._transport) as client:
            resp = client.get(
                _DATAGOV_V4_URL,
                params={"q": query, "api_key": "DEMO_KEY"},
                headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            )
            resp.raise_for_status()
            payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("Expected JSON object from data.gov search API.")
        return _parse_datagov_payload(payload, query)

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, DatasetSearchArgs)
        all_candidates: list[DatasetCandidate] = []
        source_errors: dict[str, str] = {}

        for src in args.sources:
            try:
                if src == "data.gov":
                    found = self._query_datagov(args.query, ctx.settings.tool_timeout_s)
                    all_candidates.extend(found)
                elif src == "worldbank":
                    all_candidates.extend(match_catalog(WORLD_BANK_CATALOG, args.query))
                elif src == "owid":
                    all_candidates.extend(match_catalog(OWID_CATALOG, args.query))
            except Exception as exc:
                source_errors[src] = f"{type(exc).__name__}: {exc}"

        if len(source_errors) == len(args.sources):
            raise TransientError(
                f"All dataset sources failed for query {args.query!r}.",
                details={"source_errors": source_errors},
            )

        deduped: dict[str, DatasetCandidate] = {}
        for cand in all_candidates:
            prev = deduped.get(cand.url)
            if prev is None or cand.score > prev.score:
                deduped[cand.url] = cand

        ranked = sorted(deduped.values(), key=lambda c: c.score, reverse=True)[: args.max_results]
        if not ranked:
            raise ToolOutputInvalidError(
                f"No dataset candidates found for query {args.query!r}.",
                details={"source_errors": source_errors},
            )

        return {
            "candidates": [c.model_dump() for c in ranked],
            "queries_tried": [args.query],
            "source_errors": source_errors,
        }
