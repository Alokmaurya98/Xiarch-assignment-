"""Streaming dataset download, format/encoding detection, and normalization."""

from __future__ import annotations

import hashlib
import json
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent.errors import (
    BadInputError,
    DeadLinkError,
    ParseError,
    RateLimitedError,
    TooLargeError,
    TransientError,
)
from agent.schemas import ToolName
from agent.tools._fetch_helpers import (
    USER_AGENT,
    check_http_status,
    detect_delimiter,
    detect_encoding,
    extract_csv_from_zip,
    fetch_worldbank,
    infer_format,
    looks_like_html,
)
from agent.tools.base import Tool, ToolContext


class DatasetFetchArgs(BaseModel):
    """Arguments for dataset_fetch."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1)
    source: str = Field(min_length=1)
    format_hint: str | None = None


class DatasetFetchTool(Tool):
    """Downloads tabular datasets safely with size limits, encoding detection, and normalization."""

    name: ClassVar[ToolName] = ToolName.DATASET_FETCH
    description: ClassVar[str] = (
        "Download a dataset URL into the run workspace and detect format, encoding, and delimiter."
    )
    args_model: ClassVar[type[BaseModel]] = DatasetFetchArgs

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, DatasetFetchArgs)
        data_dir = ctx.run_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        max_bytes = int(ctx.settings.max_download_mb * 1024 * 1024)

        if args.source.lower() == "worldbank":
            return fetch_worldbank(
                args.url,
                data_dir,
                max_bytes=max_bytes,
                timeout_s=ctx.settings.tool_timeout_s,
                transport=self._transport,
            )

        tmp_path = data_dir / "raw.download"
        hasher = hashlib.sha256()
        downloaded = 0
        prefix = bytearray()
        content_type = ""

        try:
            with httpx.Client(
                timeout=ctx.settings.tool_timeout_s,
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                with client.stream("GET", args.url, headers={"User-Agent": USER_AGENT}) as resp:
                    check_http_status(resp, args.url)
                    content_type = resp.headers.get("content-type", "")
                    cl_header = resp.headers.get("content-length")
                    if cl_header is not None:
                        try:
                            if int(cl_header) > max_bytes:
                                raise TooLargeError(
                                    f"Dataset Content-Length ({cl_header} bytes) exceeds "
                                    f"{ctx.settings.max_download_mb} MB cap."
                                )
                        except ValueError:
                            pass

                    with tmp_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if not chunk:
                                continue
                            downloaded += len(chunk)
                            if downloaded > max_bytes:
                                limit_mb = ctx.settings.max_download_mb
                                raise TooLargeError(f"Streamed dataset exceeded {limit_mb} MB cap.")
                            if len(prefix) < 131072:
                                prefix.extend(chunk[: 131072 - len(prefix)])
                            hasher.update(chunk)
                            fh.write(chunk)
        except (DeadLinkError, RateLimitedError, TooLargeError, TransientError, BadInputError):
            tmp_path.unlink(missing_ok=True)
            raise
        except httpx.TimeoutException as exc:
            tmp_path.unlink(missing_ok=True)
            raise TransientError(f"Download timed out for {args.url}") from exc
        except httpx.TransportError as exc:
            tmp_path.unlink(missing_ok=True)
            raise TransientError(f"Download connection failed for {args.url}: {exc}") from exc

        if downloaded == 0:
            tmp_path.unlink(missing_ok=True)
            raise ParseError(f"Downloaded empty response from {args.url}.")

        fmt = infer_format(args.format_hint, args.url, content_type)
        if fmt not in ("xlsx", "zip") and looks_like_html(content_type, bytes(prefix)):
            tmp_path.unlink(missing_ok=True)
            raise ParseError(f"Expected {fmt} dataset from {args.url}, but server returned HTML.")

        sha256_hex = hasher.hexdigest()
        prefix_bytes = bytes(prefix)
        final_bytes = downloaded

        if fmt == "zip":
            final_path = data_dir / "raw.csv"
            final_bytes, prefix_bytes, sha256_hex = extract_csv_from_zip(
                tmp_path, final_path, max_bytes
            )
            tmp_path.unlink(missing_ok=True)
            fmt = "csv"
        else:
            final_path = data_dir / f"raw.{fmt}"
            if final_path.exists():
                final_path.unlink()
            tmp_path.replace(final_path)

        encoding = "binary"
        delimiter: str | None = None
        rows_estimate: int | None = None

        if fmt == "csv":
            encoding = detect_encoding(prefix_bytes)
            sample_text = prefix_bytes.decode(encoding, errors="replace")
            delimiter = detect_delimiter(sample_text)
            with final_path.open("r", encoding=encoding, errors="replace") as fh:
                line_count = sum(1 for ln in fh if ln.strip())
            rows_estimate = max(0, line_count - 1)
        elif fmt == "json":
            encoding = detect_encoding(prefix_bytes)
            try:
                parsed = json.loads(final_path.read_text(encoding=encoding))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ParseError(f"Downloaded JSON file is malformed: {exc}") from exc
            if isinstance(parsed, list):
                rows_estimate = len(parsed)
            elif isinstance(parsed, dict):
                rows_estimate = 1

        return {
            "path": f"data/raw.{fmt}",
            "bytes": final_bytes,
            "format": fmt,
            "encoding": encoding,
            "delimiter": delimiter,
            "sha256": sha256_hex,
            "rows_estimate": rows_estimate,
        }
