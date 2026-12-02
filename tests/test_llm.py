"""Tests for agent.llm extraction, NemotronClient, structured repair, FakeLLM, and HTTP mapping."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import BaseModel

from agent.budget import Budget
from agent.config import Settings
from agent.errors import (
    BadInputError,
    LLMOutputInvalidError,
    RateLimitedError,
    TransientError,
)
from agent.llm import (
    AnthropicClient,
    FakeLLM,
    NemotronClient,
    OpenAICompatClient,
    build_client,
    complete_structured,
    extract_code,
    extract_json,
)
from agent.schemas import EventType, TraceEvent
from agent.tracing import Tracer


class _SamplePayload(BaseModel):
    topic: str
    count: int


def test_extract_json_fenced_prose_and_think_tags() -> None:
    fenced = 'Here is the JSON:\n```json\n{"topic": "co2", "count": 3}\n```\nDone!'
    assert extract_json(fenced) == {"topic": "co2", "count": 3}

    prose = 'Sure! The output is {"topic": "gdp", "count": 5} hope that helps.'
    assert extract_json(prose) == {"topic": "gdp", "count": 5}

    with_think = '<think>Maybe {"wrong": 1}?</think>\n{"topic": "energy", "count": 2}'
    assert extract_json(with_think) == {"topic": "energy", "count": 2}

    arr_prose = 'Results:\n[{"a": 1}, {"a": 2}]'
    assert extract_json(arr_prose) == [{"a": 1}, {"a": 2}]

    with pytest.raises(ValueError):
        extract_json("not json at all")


def test_extract_code_fenced_raw_and_think_tags() -> None:
    text = (
        "<think>draft print(0)</think>\nExplanation\n```python\nimport pandas as pd\nprint(1)\n```"
    )
    assert extract_code(text) == "import pandas as pd\nprint(1)"
    assert extract_code("print('raw')") == "print('raw')"


def test_complete_structured_repairs_invalid_then_succeeds(tmp_path: Path) -> None:
    tracer = Tracer.create(tmp_path)
    events: list[TraceEvent] = []
    tracer.subscribe(events.append)
    budget = Budget(Settings(), tracer=tracer)

    llm = FakeLLM(
        [
            '{"topic": "co2"}',
            '```json\n{"topic": "co2", "count": 4}\n```',
        ]
    )
    out = complete_structured(
        llm,
        system="sys",
        prompt="give json",
        schema=_SamplePayload,
        budget=budget,
        tracer=tracer,
        max_repairs=1,
    )
    tracer.close()

    assert out == _SamplePayload(topic="co2", count=4)
    assert len(llm.calls) == 2
    repair_prompt = llm.calls[1]["messages"][-1]["content"].lower()
    assert "missing" in repair_prompt or "count" in repair_prompt
    assert budget.usage().llm_calls == 2
    assert [e.type for e in events] == [EventType.LLM_CALLED, EventType.LLM_CALLED]


def test_complete_structured_raises_when_repair_also_invalid() -> None:
    llm = FakeLLM(["bad json", '{"topic": "x", "count": "not_an_int"}'])
    with pytest.raises(LLMOutputInvalidError):
        complete_structured(
            llm,
            system="sys",
            prompt="give json",
            schema=_SamplePayload,
            max_repairs=1,
        )


def test_fake_llm_can_raise_exceptions() -> None:
    llm = FakeLLM(["first", ValueError("boom"), "third"])
    assert llm.complete(system="s", messages=[]).text == "first"
    with pytest.raises(ValueError, match="boom"):
        llm.complete(system="s", messages=[])
    assert llm.complete(system="s", messages=[]).text == "third"


@respx.mock
def test_nemotron_client_thinking_control_and_secret_safety(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(BadInputError, match="NVIDIA API key"):
        NemotronClient(api_key="")

    secret = "nvapi-secret-xyz"
    route = respx.post("https://integrate.api.nvidia.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '<think>reasoning</think>\n{"ok": true}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )
    )
    client = NemotronClient(api_key=f'  "Bearer {secret}"  ', thinking=True)
    resp = client.complete(
        system="Output JSON only.",
        messages=[{"role": "user", "content": "Analyze CO2."}],
    )
    assert resp.text == '{"ok": true}'
    assert route.calls[0].request.headers["authorization"] == f"Bearer {secret}"
    sent = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert sent["model"] == "nvidia/nemotron-3-ultra-550b-a55b"
    assert sent["chat_template_kwargs"] == {"enable_thinking": True}
    assert sent["messages"][0] == {"role": "system", "content": "Output JSON only."}
    assert sent["messages"][1] == {"role": "user", "content": "Analyze CO2."}
    assert sent["temperature"] == 1.0
    assert sent["top_p"] == 0.95

    quiet_client = NemotronClient(api_key=secret, thinking=False)
    quiet_client.complete(
        system="Output JSON only.",
        messages=[{"role": "user", "content": "Analyze CO2."}],
    )
    sent_quiet = json.loads(route.calls[1].request.content.decode("utf-8"))
    assert sent_quiet["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent_quiet["temperature"] == 0.0
    assert "top_p" not in sent_quiet

    respx.post("https://integrate.api.nvidia.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            401,
            json={
                "status": 401,
                "title": "Unauthorized",
                "detail": "Invalid JWT serialization: Missing dot delimiter(s)",
            },
        )
    )
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(BadInputError) as exc_401:
            client.complete(system="sys", messages=[{"role": "user", "content": "hi"}])
    assert "nvapi-" in str(exc_401.value)
    assert secret not in str(exc_401.value)
    assert secret not in caplog.text


@respx.mock
def test_anthropic_client_http_status_mapping_and_no_secret_leak(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-ant-super-secret-xyz"
    client = AnthropicClient(api_key=secret, model="claude-3-5-sonnet-latest")

    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "3.5"})
    )
    with pytest.raises(RateLimitedError) as exc_429:
        client.complete(system="sys", messages=[{"role": "user", "content": "hi"}])
    assert exc_429.value.retry_after_s == 3.5

    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(503, text="unavailable")
    )
    with pytest.raises(TransientError):
        client.complete(system="sys", messages=[{"role": "user", "content": "hi"}])

    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(400, text="bad model")
    )
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(BadInputError) as exc_400:
            client.complete(system="sys", messages=[{"role": "user", "content": "hi"}])
    assert secret not in str(exc_400.value)
    assert secret not in caplog.text


@respx.mock
def test_openai_compat_client_timeout_and_success() -> None:
    client = OpenAICompatClient(
        api_key="sk-open-secret",
        model="gpt-4o-mini",
        base_url="https://example.test/v1",
    )
    respx.post("https://example.test/v1/chat/completions").mock(
        side_effect=httpx.ReadTimeout("timed out")
    )
    with pytest.raises(TransientError):
        client.complete(system="sys", messages=[{"role": "user", "content": "hi"}])

    respx.post("https://example.test/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "hello"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7},
            },
        )
    )
    resp = client.complete(system="sys", messages=[{"role": "user", "content": "hi"}])
    assert resp.text == "hello"
    assert resp.input_tokens == 11
    assert resp.output_tokens == 7


def test_build_client_selects_provider() -> None:
    n = build_client(Settings(llm_provider="nvidia", llm_api_key="nvapi-k"))
    assert isinstance(n, NemotronClient)
    a = build_client(Settings(llm_provider="anthropic", llm_api_key="k1"))
    assert isinstance(a, AnthropicClient)
    o = build_client(Settings(llm_provider="openai_compat", llm_api_key="k2"))
    assert isinstance(o, OpenAICompatClient)
