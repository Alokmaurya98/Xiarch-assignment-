"""Compact tabular dataset profiler with quality flag detection."""

from __future__ import annotations

import csv
import math
import re
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pandas as pd
from charset_normalizer import from_bytes
from pydantic import BaseModel, ConfigDict, Field

from agent.errors import BadInputError, ParseError
from agent.schemas import ToolName
from agent.tools.base import Tool, ToolContext

_YEAR_COL_RE = re.compile(r"(year|yr|date|time)", re.IGNORECASE)


class DataProfilerArgs(BaseModel):
    """Arguments for data_profiler."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    sample_rows: int = Field(default=5, ge=1, le=20)
    max_columns: int = Field(default=60, ge=1, le=200)


def _json_safe(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (np.integer,)):
        return int(val)
    if isinstance(val, (np.floating, float)):
        fval = float(val)
        return None if (math.isnan(fval) or math.isinf(fval)) else round(fval, 6)
    if isinstance(val, (np.bool_, bool)):
        return bool(val)
    if pd.isna(val):
        return None
    text = str(val)
    return text[:120] + "..." if len(text) > 120 else text


def _detect_csv_params(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()[:65536]
    encoding = "utf-8"
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        best = from_bytes(raw).best()
        if best is not None:
            enc = best.encoding.lower().replace("_", "-")
            encoding = "utf-8" if enc == "ascii" else enc
        else:
            encoding = "latin-1"

    sample_text = raw.decode(encoding, errors="replace")
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:10]
    delimiter = ","
    if lines:
        try:
            delimiter = csv.Sniffer().sniff("\n".join(lines), delimiters=",;\t|").delimiter
        except csv.Error:
            counts = {d: sum(ln.count(d) for ln in lines) for d in (",", ";", "\t", "|")}
            best_delim = max(counts, key=lambda k: counts[k])
            if counts[best_delim] > 0:
                delimiter = best_delim
    return encoding, delimiter


def _load_dataframe(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    try:
        if suffix == ".xlsx":
            return pd.read_excel(path)
        if suffix == ".json":
            return pd.read_json(path)
        encoding, delimiter = _detect_csv_params(path)
        return pd.read_csv(path, encoding=encoding, sep=delimiter)
    except Exception as exc:
        raise ParseError(
            f"Failed to read dataset '{path.name}': {type(exc).__name__}: {exc}",
            details={"path": path.name},
        ) from exc


def _is_mixed_types(series: pd.Series[Any]) -> bool:
    non_null = [v for v in series.dropna().tolist() if str(v).strip() != ""]
    if len(non_null) < 2:
        return False
    num_count = 0
    str_count = 0
    for val in non_null[:200]:
        if isinstance(val, bool):
            str_count += 1
            continue
        try:
            fval = float(val)
            if math.isfinite(fval):
                num_count += 1
            else:
                str_count += 1
        except (TypeError, ValueError):
            str_count += 1
        if num_count > 0 and str_count > 0:
            return True
    return False


def _detect_year_range(df: pd.DataFrame) -> list[int] | None:
    year_cols = [str(c) for c in df.columns if _YEAR_COL_RE.search(str(c))]
    # Prefer columns explicitly containing "year"
    year_cols.sort(key=lambda c: 0 if "year" in c.lower() else 1)
    for col in year_cols:
        ser = df[col].dropna()
        if ser.empty:
            continue
        numeric = pd.to_numeric(ser, errors="coerce").dropna()
        if not numeric.empty and (numeric % 1 == 0).all():
            return [int(numeric.min()), int(numeric.max())]
        dt = pd.to_datetime(ser, errors="coerce").dropna()
        if not dt.empty:
            return [int(dt.dt.year.min()), int(dt.dt.year.max())]
    return None


class DataProfilerTool(Tool):
    """Profiles a CSV, JSON, or XLSX dataset and flags data quality issues."""

    name: ClassVar[ToolName] = ToolName.DATA_PROFILER
    description: ClassVar[str] = (
        "Inspect schema, null rates, numeric stats, sample rows, and quality flags of a dataset."
    )
    args_model: ClassVar[type[BaseModel]] = DataProfilerArgs

    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        assert isinstance(args, DataProfilerArgs)
        run_root = ctx.run_dir.resolve()
        target = (run_root / args.path).resolve()
        if run_root not in target.parents and target != run_root:
            raise BadInputError(f"Path '{args.path}' escapes the run workspace.")
        if not target.exists():
            raise BadInputError(f"Dataset file '{args.path}' does not exist.")

        df = _load_dataframe(target)
        rows = int(len(df))
        cols = [str(c) for c in df.columns][: args.max_columns]
        sub = df[df.columns[: args.max_columns]]

        dtypes = {str(c): str(sub[c].dtype) for c in sub.columns}
        null_pct: dict[str, float] = {}
        numeric_stats: dict[str, dict[str, float | None]] = {}
        top_values: dict[str, list[list[Any]]] = {}
        quality_flags: list[dict[str, Any]] = []

        if rows < 30:
            quality_flags.append(
                {
                    "code": "too_few_rows",
                    "column": None,
                    "detail": f"Dataset has only {rows} rows (< 30).",
                }
            )

        duplicate_rows = int(df.duplicated().sum()) if rows > 0 else 0
        if rows > 0 and (duplicate_rows / rows) > 0.05:
            quality_flags.append(
                {
                    "code": "duplicate_rows",
                    "column": None,
                    "detail": f"{duplicate_rows} duplicate rows ({duplicate_rows / rows:.1%}).",
                }
            )

        for col_raw in sub.columns:
            col = str(col_raw)
            ser = sub[col_raw]
            null_count = int(ser.isna().sum())
            pct = round((null_count / rows) * 100.0, 2) if rows > 0 else 0.0
            null_pct[col] = pct

            if rows > 0 and null_count == rows:
                quality_flags.append(
                    {
                        "code": "all_null_column",
                        "column": col,
                        "detail": "Column contains 100% missing values.",
                    }
                )
            elif pct > 60.0:
                quality_flags.append(
                    {
                        "code": "high_null_column",
                        "column": col,
                        "detail": f"Column has {pct:.1f}% missing values (> 60%).",
                    }
                )

            non_null = ser.dropna()
            if rows > 1 and len(non_null) > 1 and int(non_null.nunique()) == 1:
                quality_flags.append(
                    {
                        "code": "constant_column",
                        "column": col,
                        "detail": "Column has only a single unique non-null value.",
                    }
                )

            if pd.api.types.is_numeric_dtype(ser) and not pd.api.types.is_bool_dtype(ser):
                if not non_null.empty:
                    std_val = float(non_null.std(ddof=1)) if len(non_null) > 1 else 0.0
                    numeric_stats[col] = {
                        "min": _json_safe(non_null.min()),
                        "max": _json_safe(non_null.max()),
                        "mean": _json_safe(non_null.mean()),
                        "std": _json_safe(std_val),
                    }
            else:
                if _is_mixed_types(ser):
                    quality_flags.append(
                        {
                            "code": "mixed_types",
                            "column": col,
                            "detail": "Column mixes numeric and non-numeric values.",
                        }
                    )
                vc = non_null.astype(str).value_counts().head(5)
                top_values[col] = [[_json_safe(idx), int(cnt)] for idx, cnt in vc.items()]

        sample = [
            {str(k): _json_safe(v) for k, v in row.items()}
            for row in sub.head(args.sample_rows).to_dict(orient="records")
        ]

        return {
            "rows": rows,
            "columns": cols,
            "dtypes": dtypes,
            "null_pct": null_pct,
            "duplicate_rows": duplicate_rows,
            "numeric_stats": numeric_stats,
            "top_values": top_values,
            "sample": sample,
            "year_range": _detect_year_range(df),
            "quality_flags": quality_flags,
        }
