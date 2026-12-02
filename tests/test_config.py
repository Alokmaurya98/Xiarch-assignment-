"""Tests for agent.config Settings loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.config import Settings


def test_settings_defaults_from_empty_env() -> None:
    s = Settings.from_env({})
    assert s.llm_provider == "nvidia"
    assert s.llm_model == "nvidia/nemotron-3-ultra-550b-a55b"
    assert s.llm_base_url == "https://integrate.api.nvidia.com/v1"
    assert s.llm_temperature == 0.0
    assert s.llm_thinking is False
    assert s.max_steps == 30
    assert s.runs_dir == Path("runs")


def test_settings_nvidia_env_and_thinking_toggle() -> None:
    s = Settings.from_env(
        {
            "AGENT_LLM_PROVIDER": "nemotron_ultra",
            "NVIDIA_API_KEY": "nvapi-test-key",
            "AGENT_LLM_THINKING": "true",
            "AGENT_LLM_BASE_URL": "https://openrouter.ai/api/v1/",
        }
    )
    assert s.llm_provider == "nvidia"
    assert s.llm_api_key == "nvapi-test-key"
    assert s.llm_thinking is True
    assert s.llm_base_url == "https://openrouter.ai/api/v1"


def test_settings_openai_compat_and_anthropic_fallback_keys() -> None:
    s = Settings.from_env(
        {
            "AGENT_LLM_PROVIDER": "openai_compat",
            "OPENAI_API_KEY": "sk-test-123",
            "AGENT_LLM_BASE_URL": "https://openrouter.ai/api/v1/",
            "AGENT_MAX_REPLANS": "4",
        }
    )
    assert s.llm_provider == "openai_compat"
    assert s.llm_model == "gpt-4o-mini"
    assert s.llm_api_key == "sk-test-123"
    assert s.llm_base_url == "https://openrouter.ai/api/v1"
    assert s.max_replans == 4

    a = Settings.from_env({"AGENT_LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "sk-ant-1"})
    assert a.llm_provider == "anthropic"
    assert a.llm_model == "claude-3-5-sonnet-latest"
    assert a.llm_api_key == "sk-ant-1"


def test_settings_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="Unsupported AGENT_LLM_PROVIDER"):
        Settings.from_env({"AGENT_LLM_PROVIDER": "unknown"})
