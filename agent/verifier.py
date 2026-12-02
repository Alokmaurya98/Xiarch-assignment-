"""Verification gates for dataset usability, cleaning quality, and insight grounding."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from agent.schemas import Insight, VerifierAction, VerifierDecision

if TYPE_CHECKING:
    from agent.executor import ExecutionRecord

MIN_ROWS = 30
MAX_NULL_FRACTION = 0.6
MIN_CLEAN_RETENTION = 0.5

_RESULT_LINE_RE = re.compile(r"^RESULT\s+([a-z0-9_]+)=(.+)$", re.MULTILINE)
_PROSE_NUM_RE = re.compile(r"(?<![a-zA-Z0-9_.])(?:(?<!\d)-)?\d+(?:,\d{3})*(?:\.\d+)?")
_PLAIN_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _parse_numeric(val: str | int | float) -> tuple[float, int] | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return float(val), 0
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        text = str(val)
        decimals = len(text.split(".", 1)[1]) if "." in text else 0
        return val, decimals
    cleaned = val.strip().replace(",", "").rstrip("%").strip()
    if not _PLAIN_NUM_RE.match(cleaned):
        return None
    num = float(cleaned)
    if not math.isfinite(num):
        return None
    decimals = len(cleaned.split(".", 1)[1]) if "." in cleaned else 0
    return num, decimals


def _numbers_match(
    claim_num: float,
    claim_decimals: int,
    res_num: float,
) -> bool:
    if math.isclose(claim_num, res_num, rel_tol=0.005, abs_tol=1e-9):
        return True
    if round(res_num, claim_decimals) == round(claim_num, claim_decimals):
        return True
    return False


def _extract_key_columns(
    raw: Mapping[str, Any],
    analysis_questions: list[str] | None,
) -> set[str]:
    numeric_cols = {
        str(c)
        for c in (raw.get("numeric_stats") or {}).keys()
        if str(c).lower() not in {"id", "index", "unnamed: 0"}
    }
    null_pct: Mapping[str, Any] = raw.get("null_pct") or {}
    usable_numeric = {c for c in numeric_cols if float(null_pct.get(c, 0.0)) < 100.0}
    if not analysis_questions:
        return usable_numeric

    q_text = " ".join(analysis_questions).lower()
    mentioned = set()
    for col in usable_numeric:
        tokens = [t for t in re.split(r"[^a-z0-9]+", col.lower()) if len(t) >= 3]
        if col.lower() in q_text or any(tok in q_text for tok in tokens):
            mentioned.add(col)
    return mentioned or usable_numeric


class Verifier:
    """Deterministic checks preventing bad data, broken cleaning, or hallucinated numbers."""

    def dataset_usable(self, profile: Mapping[str, Any]) -> VerifierDecision:
        """Check whether a freshly fetched raw dataset is viable for analysis."""
        reasons: list[str] = []
        rows = int(profile.get("rows", 0))
        cols = list(profile.get("columns") or [])
        null_pct: Mapping[str, Any] = profile.get("null_pct") or {}
        numeric_stats: Mapping[str, Any] = profile.get("numeric_stats") or {}

        if rows < MIN_ROWS:
            reasons.append(f"Dataset has only {rows} rows (minimum {MIN_ROWS}).")
        if not cols:
            reasons.append("Dataset has zero columns.")

        max_null_pct = MAX_NULL_FRACTION * 100.0
        if numeric_stats:
            high_null_num = [c for c in numeric_stats if float(null_pct.get(c, 0.0)) > max_null_pct]
            if len(high_null_num) == len(numeric_stats):
                reasons.append(
                    f"All numeric columns exceed {max_null_pct:.0f}% missing values: "
                    f"{', '.join(high_null_num)}."
                )
        elif cols:
            high_null_all = [c for c in cols if float(null_pct.get(c, 0.0)) > max_null_pct]
            if len(high_null_all) == len(cols):
                reasons.append(f"All columns exceed {max_null_pct:.0f}% missing values.")

        if reasons:
            return VerifierDecision(
                ok=False,
                action=VerifierAction.FALLBACK,
                reasons=reasons,
                feedback=" ".join(reasons),
            )
        return VerifierDecision(ok=True, action=VerifierAction.OK, reasons=["Dataset is usable."])

    def quality_gate(
        self,
        raw: Mapping[str, Any],
        clean: Mapping[str, Any],
        *,
        analysis_questions: list[str] | None = None,
    ) -> VerifierDecision:
        """Verify that cleaning did not collapse rows, lose key columns, or leave empty columns."""
        reasons: list[str] = []
        raw_rows = int(raw.get("rows", 0))
        clean_rows = int(clean.get("rows", 0))
        clean_cols = {str(c) for c in (clean.get("columns") or [])}
        clean_null_pct: Mapping[str, Any] = clean.get("null_pct") or {}
        max_null_pct = MAX_NULL_FRACTION * 100.0

        if clean_rows < MIN_ROWS:
            reasons.append(f"Cleaned dataset has only {clean_rows} rows (minimum {MIN_ROWS}).")

        if raw_rows > 0 and clean_rows < int(raw_rows * MIN_CLEAN_RETENTION):
            pct = (clean_rows / raw_rows) * 100.0
            reasons.append(
                f"Cleaning dropped too many rows: {clean_rows}/{raw_rows} retained "
                f"({pct:.1f}% < 50.0%)."
            )

        all_null_cols = [c for c, pct in clean_null_pct.items() if float(pct) >= 100.0]
        if all_null_cols:
            reasons.append(
                f"Cleaned dataset still has all-null column(s): {', '.join(all_null_cols)}."
            )

        key_cols = _extract_key_columns(raw, analysis_questions)
        lost_cols = sorted(c for c in key_cols if c not in clean_cols)
        if lost_cols:
            reasons.append(f"Cleaning dropped key column(s): {', '.join(lost_cols)}.")

        for col in sorted(key_cols & clean_cols):
            pct = float(clean_null_pct.get(col, 0.0))
            if pct > max_null_pct:
                reasons.append(
                    f"Key column '{col}' has {pct:.1f}% missing values (limit {max_null_pct:.0f}%)."
                )

        if reasons:
            return VerifierDecision(
                ok=False,
                action=VerifierAction.RETRY,
                reasons=reasons,
                feedback="Fix cleaning script to satisfy quality gate: " + "; ".join(reasons),
            )
        return VerifierDecision(
            ok=True,
            action=VerifierAction.OK,
            reasons=["Cleaned dataset passed all quality checks."],
        )

    def ground_insights(
        self,
        insights: list[Insight],
        executions: Mapping[str, ExecutionRecord],
    ) -> list[Insight]:
        """Verify each insight value and claim numbers against RESULT lines from executions."""
        parsed_by_exec: dict[str, list[tuple[str, str]]] = {}
        for eid, rec in executions.items():
            stdout = getattr(rec, "stdout", "")
            matches = _RESULT_LINE_RE.findall(stdout)
            parsed_by_exec[eid] = [(k.strip(), v.strip()) for k, v in matches]

        out: list[Insight] = []
        for ins in insights:
            results = parsed_by_exec.get(ins.evidence_id, [])
            if not results:
                out.append(ins.model_copy(update={"grounded": False}))
                continue

            # 1. Check insight.value matches at least one RESULT line in evidence_id
            val_num = _parse_numeric(ins.value)
            value_matched = False
            numeric_results: list[float] = []
            for _, raw_res in results:
                res_num = _parse_numeric(raw_res)
                if res_num is not None:
                    numeric_results.append(res_num[0])
                if val_num is not None and res_num is not None:
                    if _numbers_match(val_num[0], val_num[1], res_num[0]):
                        value_matched = True
                elif val_num is None:
                    if str(ins.value).strip().lower() == raw_res.strip().lower():
                        value_matched = True

            if not value_matched:
                out.append(ins.model_copy(update={"grounded": False}))
                continue

            # 2. Check every number appearing in claim
            claim_ok = True
            for raw_tok in _PROSE_NUM_RE.findall(ins.claim):
                parsed = _parse_numeric(raw_tok)
                if parsed is None:
                    continue
                c_num, c_dec = parsed
                is_int = c_num.is_integer()
                if is_int and (1900 <= c_num <= 2100 or 0 <= c_num <= 10):
                    continue
                if any(_numbers_match(c_num, c_dec, r_num) for r_num in numeric_results):
                    continue
                claim_ok = False
                break

            out.append(ins.model_copy(update={"grounded": claim_ok}))

        return out


def format_profile_compact(profile: Mapping[str, Any]) -> str:
    """Serialize a dataset profile compactly for inclusion in LLM prompts."""
    return json.dumps(profile, ensure_ascii=True)
