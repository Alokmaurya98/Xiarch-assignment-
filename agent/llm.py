"""LLM client abstraction, HTTP providers (Nemotron Ultra, OpenAI, Anthropic), and FakeLLM."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict

import httpx

from agent.config import Settings
from agent.errors import (
    BadInputError,
    LLMOutputInvalidError,
    RateLimitedError,
    TransientError,
)


class Message(TypedDict):
    """Single chat message passed to LLMClient.complete."""

    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class LLMResponse:
    """Normalized text and token usage returned by an LLM call."""

    text: str
    input_tokens: int
    output_tokens: int


class LLMClient(Protocol):
    """Protocol implemented by all LLM backends and FakeLLM."""

    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        max_tokens: int = 4096,
    ) -> LLMResponse: ...


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


def _normalize_api_key(raw: str) -> str:
    """Strip accidental quotes, whitespace, or leading 'Bearer ' prefix from API keys."""
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1].strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned


def _raise_for_http_error(resp: httpx.Response, provider: str) -> None:
    status = resp.status_code
    if status == 429:
        raise RateLimitedError(
            f"{provider} rate limited request (HTTP 429).",
            retry_after_s=_parse_retry_after(resp.headers),
            details={"status_code": status},
        )
    if status >= 500:
        raise TransientError(
            f"{provider} server error (HTTP {status}).",
            details={"status_code": status},
        )
    if status >= 400:
        body_preview = resp.text[:300]
        hint = ""
        if status == 401 and "Invalid JWT serialization" in body_preview:
            hint = (
                " Hint: use an NVIDIA Build API key starting with 'nvapi-' from "
                "https://build.nvidia.com (no quotes or 'Bearer ' prefix), and ensure no stale "
                "NVIDIA_API_KEY env var overrides .env."
            )
        raise BadInputError(
            f"{provider} rejected request (HTTP {status}): {body_preview}{hint}",
            details={"status_code": status},
        )


class AnthropicClient:
    """Synchronous Anthropic Messages API client over httpx."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "claude-3-5-sonnet-latest",
        temperature: float = 0.0,
        timeout_s: float = 60.0,
        base_url: str = "https://api.anthropic.com",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cleaned_key = _normalize_api_key(api_key)
        if not cleaned_key:
            raise BadInputError("Anthropic API key is missing (set AGENT_LLM_API_KEY).")
        self._api_key = cleaned_key
        self._model = model
        self._temperature = temperature
        self._timeout_s = timeout_s
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    def complete(
        self, *, system: str, messages: list[Message], max_tokens: int = 4096
    ) -> LLMResponse:
        url = f"{self._base_url}/v1/messages"
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._model,
            "system": system,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self._temperature,
        }
        try:
            with httpx.Client(timeout=self._timeout_s, transport=self._transport) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise TransientError(f"Anthropic request timed out: {type(exc).__name__}") from exc
        except httpx.TransportError as exc:
            raise TransientError(f"Anthropic connection error: {type(exc).__name__}") from exc

        _raise_for_http_error(resp, "Anthropic")
        try:
            body = resp.json()
        except ValueError as exc:
            raise LLMOutputInvalidError("Anthropic returned non-JSON response body.") from exc

        blocks = body.get("content", [])
        text = "".join(
            b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        if not text:
            raise LLMOutputInvalidError("Anthropic response contained no text blocks.")
        usage = body.get("usage", {})
        return LLMResponse(
            text=text,
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
        )


class OpenAICompatClient:
    """Synchronous OpenAI-compatible chat completions client over httpx."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        temperature: float = 0.0,
        top_p: float | None = None,
        timeout_s: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        provider_label: str = "OpenAICompat",
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self._api_key = _normalize_api_key(api_key)
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._temperature = temperature
        self._top_p = top_p
        self._timeout_s = timeout_s
        self._transport = transport
        self._provider_label = provider_label
        self._extra_body = dict(extra_body) if extra_body else {}

    def complete(
        self, *, system: str, messages: list[Message], max_tokens: int = 4096
    ) -> LLMResponse:
        url = f"{self._base_url}/chat/completions"
        headers: dict[str, str] = {"content-type": "application/json"}
        if self._api_key:
            headers["authorization"] = f"Bearer {self._api_key}"

        chat_messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        for msg in messages:
            chat_messages.append({"role": msg["role"], "content": msg["content"]})
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": chat_messages,
            "max_tokens": max_tokens,
            "temperature": self._temperature,
        }
        if self._top_p is not None:
            payload["top_p"] = self._top_p
        if self._extra_body:
            payload.update(self._extra_body)

        try:
            with httpx.Client(timeout=self._timeout_s, transport=self._transport) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise TransientError(
                f"{self._provider_label} request timed out: {type(exc).__name__}"
            ) from exc
        except httpx.TransportError as exc:
            raise TransientError(
                f"{self._provider_label} connection error: {type(exc).__name__}"
            ) from exc

        _raise_for_http_error(resp, self._provider_label)
        try:
            body = resp.json()
        except ValueError as exc:
            raise LLMOutputInvalidError(
                f"{self._provider_label} returned non-JSON response body."
            ) from exc

        choices = body.get("choices", [])
        if not choices or not isinstance(choices[0], dict):
            raise LLMOutputInvalidError(f"{self._provider_label} response contained no choices.")
        message = choices[0].get("message", {})
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text:
            raise LLMOutputInvalidError(
                f"{self._provider_label} response contained empty message content."
            )
        usage = body.get("usage", {})
        return LLMResponse(
            text=text,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
        )


class NemotronClient(OpenAICompatClient):
    """NVIDIA Nemotron-3-Ultra-550B client using chat_template_kwargs thinking toggle."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "nvidia/nemotron-3-ultra-550b-a55b",
        base_url: str = "https://integrate.api.nvidia.com/v1",
        temperature: float | None = None,
        thinking: bool = False,
        timeout_s: float = 90.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cleaned_key = _normalize_api_key(api_key)
        if not cleaned_key:
            raise BadInputError(
                "NVIDIA API key is missing (set AGENT_LLM_API_KEY or NVIDIA_API_KEY)."
            )
        effective_temp = (1.0 if thinking else 0.0) if temperature is None else temperature
        super().__init__(
            api_key=cleaned_key,
            model=model,
            base_url=base_url,
            temperature=effective_temp,
            top_p=0.95 if thinking else None,
            timeout_s=timeout_s,
            transport=transport,
            provider_label="NemotronUltra",
            extra_body={"chat_template_kwargs": {"enable_thinking": thinking}},
        )

    def complete(
        self, *, system: str, messages: list[Message], max_tokens: int = 4096
    ) -> LLMResponse:
        resp = super().complete(system=system, messages=messages, max_tokens=max_tokens)
        return LLMResponse(
            text=strip_thinking(resp.text),
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
        )


class FakeLLM:
    """Deterministic scripted LLM client for offline unit tests."""

    def __init__(self, responses: Iterable[str | LLMResponse | Exception]) -> None:
        self._queue: list[str | LLMResponse | Exception] = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self, *, system: str, messages: list[Message], max_tokens: int = 4096
    ) -> LLMResponse:
        self.calls.append({"system": system, "messages": list(messages), "max_tokens": max_tokens})
        if not self._queue:
            raise RuntimeError("FakeLLM response queue exhausted.")
        item = self._queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, LLMResponse):
            return item
        return LLMResponse(
            text=item,
            input_tokens=max(1, len(system) // 4),
            output_tokens=max(1, len(item) // 4),
        )


def build_client(settings: Settings) -> LLMClient:
    """Instantiate the configured LLMClient from Settings."""
    if settings.llm_provider == "nvidia":
        temp = (
            1.0
            if (settings.llm_thinking and settings.llm_temperature == 0.0)
            else settings.llm_temperature
        )
        return NemotronClient(
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            base_url=settings.llm_base_url,
            temperature=temp,
            thinking=settings.llm_thinking,
        )
    if settings.llm_provider == "anthropic":
        return AnthropicClient(
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            temperature=settings.llm_temperature,
        )
    return OpenAICompatClient(
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        temperature=settings.llm_temperature,
    )


from agent.llm_structured import (  # noqa: E402
    complete_structured,
    extract_code,
    extract_json,
    strip_thinking,
)

__all__ = [
    "AnthropicClient",
    "FakeLLM",
    "LLMClient",
    "LLMResponse",
    "Message",
    "NemotronClient",
    "OpenAICompatClient",
    "build_client",
    "complete_structured",
    "extract_code",
    "extract_json",
    "strip_thinking",
]
