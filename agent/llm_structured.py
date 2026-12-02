"""Structured JSON and code extraction helpers for LLM responses."""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import TypeAdapter, ValidationError

from agent.budget import Budget
from agent.errors import LLMOutputInvalidError
from agent.llm import LLMClient, Message
from agent.schemas import EventType
from agent.tracing import Tracer

T = TypeVar("T")

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> reasoning blocks emitted by reasoning models."""
    return _THINK_BLOCK_RE.sub("", text).strip()


def extract_json(text: str) -> Any:
    """Extract and parse JSON from raw text, fenced code blocks, or leading/trailing prose."""
    stripped = strip_thinking(text)
    if not stripped:
        raise ValueError("Empty response; expected JSON.")

    for match in _JSON_FENCE_RE.finditer(stripped):
        candidate = match.group(1).strip()
        if candidate:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass

    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(stripped):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(stripped, idx)
                return obj
            except json.JSONDecodeError:
                continue

    raise ValueError("Could not extract valid JSON from response.")


def extract_code(text: str) -> str:
    """Extract Python code from the first fenced code block, or return the whole text."""
    cleaned = strip_thinking(text)
    match = _CODE_FENCE_RE.search(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


def complete_structured(
    llm: LLMClient,
    *,
    system: str,
    prompt: str,
    schema: Any,
    budget: Budget | None = None,
    tracer: Tracer | None = None,
    max_repairs: int = 1,
) -> Any:
    """Request structured JSON matching a Pydantic model or TypeAdapter, repairing once on error."""
    adapter: TypeAdapter[Any] = TypeAdapter(schema)
    messages: list[Message] = [{"role": "user", "content": prompt}]
    last_error = ""

    for attempt in range(max_repairs + 1):
        if budget is not None:
            budget.check()
        resp = llm.complete(system=system, messages=messages)
        if budget is not None:
            budget.count_llm_call(resp.input_tokens, resp.output_tokens)
        if tracer is not None:
            tracer.emit(
                EventType.LLM_CALLED,
                attempt=attempt + 1,
                input_tokens=resp.input_tokens,
                output_tokens=resp.output_tokens,
            )

        try:
            parsed = extract_json(resp.text)
            return adapter.validate_python(parsed)
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)
            if attempt >= max_repairs:
                raise LLMOutputInvalidError(
                    f"LLM output failed validation after {attempt + 1} attempt(s): {last_error}",
                    details={"validation_error": last_error},
                ) from exc
            messages.append({"role": "assistant", "content": resp.text})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous reply was not valid. Error: {last_error}\n"
                        "Reply again with ONLY the corrected JSON, no commentary."
                    ),
                }
            )

    raise LLMOutputInvalidError(f"LLM output failed validation: {last_error}")
