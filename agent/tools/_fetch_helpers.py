"""Helper utilities for dataset_fetch: HTTP errors, encoding/delimiter, World Bank, and ZIP CSVs."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx
from charset_normalizer import from_bytes

from agent.errors import (
    BadInputError,
    DeadLinkError,
    ParseError,
    RateLimitedError,
    TooLargeError,
    TransientError,
)

USER_AGENT = "DataAnalystAgent/0.1 (autonomous-data-analyst; educational-project)"
_MAX_WB_PAGES = 20
_HTML_START_RE = re.compile(r"^\s*(?:<!doctype\s+html|<html|<head|<body)", re.IGNORECASE)


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


def check_http_status(resp: httpx.Response, url: str) -> None:
    """Classify non-2xx HTTP responses into typed AgentErrors."""
    status = resp.status_code
    if status in (404, 410):
        raise DeadLinkError(
            f"Dataset URL returned HTTP {status}: {url}",
            details={"status_code": status, "url": url},
        )
    if status == 429:
        raise RateLimitedError(
            f"Rate limited fetching {url} (HTTP 429).",
            retry_after_s=_parse_retry_after(resp.headers),
            details={"status_code": status, "url": url},
        )
    if status >= 500:
        raise TransientError(
            f"Upstream server error HTTP {status} for {url}.",
            details={"status_code": status, "url": url},
        )
    if status >= 400:
        raise BadInputError(
            f"Client error HTTP {status} fetching {url}.",
            details={"status_code": status, "url": url},
        )


def detect_encoding(sample: bytes) -> str:
    """Detect text encoding of raw bytes with UTF-8 fast path."""
    if not sample:
        return "utf-8"
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    match = from_bytes(sample).best()
    if match is not None:
        enc = match.encoding.lower().replace("_", "-")
        return "utf-8" if enc == "ascii" else enc
    return "latin-1"


def detect_delimiter(sample_text: str) -> str:
    """Infer CSV delimiter via csv.Sniffer with frequency fallback."""
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:10]
    snippet = "\n".join(lines)
    if snippet:
        try:
            return csv.Sniffer().sniff(snippet, delimiters=",;\t|").delimiter
        except csv.Error:
            pass
    counts = {d: sum(ln.count(d) for ln in lines) for d in (",", ";", "\t", "|")}
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else ","


def looks_like_html(content_type: str, raw_prefix: bytes) -> bool:
    """Return True if response headers or prefix bytes look like an HTML page."""
    if "text/html" in content_type.lower():
        return True
    prefix_text = raw_prefix[:512].decode("utf-8", errors="ignore")
    return bool(_HTML_START_RE.match(prefix_text))


def infer_format(format_hint: str | None, url: str, content_type: str) -> str:
    """Infer dataset format from hint, Content-Type, or URL extension."""
    hint = (format_hint or "").strip().lower()
    if hint in {"csv", "json", "xlsx", "zip"}:
        return hint
    ct = content_type.lower()
    path_lower = url.lower().split("?", 1)[0]
    if "zip" in ct or path_lower.endswith(".zip"):
        return "zip"
    if "spreadsheetml" in ct or path_lower.endswith(".xlsx"):
        return "xlsx"
    if "application/json" in ct or path_lower.endswith(".json"):
        return "json"
    return "csv"


def extract_csv_from_zip(
    zip_path: Path,
    dest_csv: Path,
    max_bytes: int,
) -> tuple[int, bytes, str]:
    """Safely extract the first CSV entry from a ZIP archive with zip-bomb protection."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            csv_members = [
                info
                for info in zf.infolist()
                if not info.is_dir()
                and info.filename.lower().endswith(".csv")
                and not info.filename.startswith("__MACOSX/")
                and ".." not in info.filename.replace("\\", "/").split("/")
            ]
            if not csv_members:
                raise ParseError("ZIP archive contained no CSV file.")
            member = csv_members[0]
            if member.file_size > max_bytes:
                raise TooLargeError(
                    f"Extracted CSV '{member.filename}' exceeds {max_bytes} byte cap."
                )

            hasher = hashlib.sha256()
            prefix = bytearray()
            total = 0
            with zf.open(member, "r") as src, dest_csv.open("wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        dst.close()
                        dest_csv.unlink(missing_ok=True)
                        raise TooLargeError("Uncompressed ZIP entry exceeded download size cap.")
                    if len(prefix) < 131072:
                        prefix.extend(chunk[: 131072 - len(prefix)])
                    hasher.update(chunk)
                    dst.write(chunk)
            return total, bytes(prefix), hasher.hexdigest()
    except zipfile.BadZipFile as exc:
        raise ParseError(f"Downloaded ZIP archive is invalid: {exc}") from exc


def _with_page(url: str, page: int) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["format"] = ["json"]
    qs["per_page"] = ["1000"]
    qs["page"] = [str(page)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def fetch_worldbank(
    url: str,
    data_dir: Path,
    max_bytes: int,
    timeout_s: float,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Paginate World Bank Indicators JSON and flatten into data/raw.csv."""
    all_rows: list[dict[str, Any]] = []
    total_bytes = 0

    with httpx.Client(timeout=timeout_s, follow_redirects=True, transport=transport) as client:
        page = 1
        total_pages = 1
        while page <= total_pages and page <= _MAX_WB_PAGES:
            page_url = _with_page(url, page)
            try:
                resp = client.get(page_url, headers={"User-Agent": USER_AGENT})
            except httpx.TimeoutException as exc:
                raise TransientError(f"World Bank request timed out: {page_url}") from exc
            except httpx.TransportError as exc:
                raise TransientError(f"World Bank connection error: {exc}") from exc

            check_http_status(resp, page_url)
            total_bytes += len(resp.content)
            if total_bytes > max_bytes:
                raise TooLargeError(
                    f"World Bank download exceeded {max_bytes // (1024 * 1024)} MB cap."
                )

            try:
                payload = resp.json()
            except ValueError as exc:
                raise ParseError("World Bank endpoint did not return valid JSON.") from exc

            if not isinstance(payload, list) or not payload:
                raise ParseError("Unexpected World Bank JSON envelope.")

            meta = payload[0]
            if isinstance(meta, dict) and "message" in meta:
                raise ParseError(f"World Bank API error: {meta['message']}")
            if len(payload) < 2 or not isinstance(payload[1], list):
                break
            if isinstance(meta, dict):
                total_pages = int(meta.get("pages", 1) or 1)

            for row in payload[1]:
                if isinstance(row, dict):
                    all_rows.append(row)
            page += 1

    if not all_rows:
        raise ParseError("World Bank indicator returned zero rows.")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["indicator_id", "indicator", "country", "country_iso3", "year", "value"])
    for row in all_rows:
        raw_ind = row.get("indicator")
        ind: dict[str, Any] = raw_ind if isinstance(raw_ind, dict) else {}
        raw_ctry = row.get("country")
        ctry: dict[str, Any] = raw_ctry if isinstance(raw_ctry, dict) else {}
        writer.writerow(
            [
                ind.get("id", ""),
                ind.get("value", ""),
                ctry.get("value", ""),
                row.get("countryiso3code", ""),
                row.get("date", ""),
                "" if row.get("value") is None else row.get("value"),
            ]
        )

    encoded = buf.getvalue().encode("utf-8")
    (data_dir / "raw.csv").write_bytes(encoded)
    return {
        "path": "data/raw.csv",
        "bytes": len(encoded),
        "format": "csv",
        "encoding": "utf-8",
        "delimiter": ",",
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "rows_estimate": len(all_rows),
    }
