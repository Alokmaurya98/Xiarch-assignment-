"""Configuration management loaded from environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ProviderName = Literal["nvidia", "anthropic", "openai_compat"]


class Settings(BaseModel):
    """Runtime settings for LLM provider, budgets, tools, and storage."""

    model_config = ConfigDict(extra="forbid")

    llm_provider: ProviderName = "nvidia"
    llm_model: str = "nvidia/nemotron-3-ultra-550b-a55b"
    llm_api_key: str = ""
    llm_base_url: str = "https://integrate.api.nvidia.com/v1"
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_thinking: bool = False

    max_steps: int = Field(default=30, ge=1)
    max_replans: int = Field(default=2, ge=0)
    max_code_repairs: int = Field(default=3, ge=0)
    max_llm_calls: int = Field(default=30, ge=1)
    max_wall_seconds: float = Field(default=300.0, gt=0.0)

    max_download_mb: float = Field(default=25.0, gt=0.0)
    tool_timeout_s: float = Field(default=30.0, gt=0.0)
    sandbox_timeout_s: float = Field(default=30.0, gt=0.0)

    runs_dir: Path = Path("runs")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build Settings from environment mapping (defaults to os.environ)."""
        src = os.environ if env is None else env

        raw_provider = src.get("AGENT_LLM_PROVIDER", "nvidia").strip().lower()
        provider: ProviderName
        if raw_provider in ("nvidia", "nemotron", "nemotron_ultra"):
            provider = "nvidia"
        elif raw_provider == "openai_compat":
            provider = "openai_compat"
        elif raw_provider == "anthropic":
            provider = "anthropic"
        else:
            raise ValueError(
                f"Unsupported AGENT_LLM_PROVIDER={raw_provider!r}; "
                "expected 'nvidia', 'anthropic', or 'openai_compat'."
            )

        default_models: dict[ProviderName, str] = {
            "nvidia": "nvidia/nemotron-3-ultra-550b-a55b",
            "anthropic": "claude-3-5-sonnet-latest",
            "openai_compat": "gpt-4o-mini",
        }
        default_urls: dict[ProviderName, str] = {
            "nvidia": "https://integrate.api.nvidia.com/v1",
            "anthropic": "https://api.anthropic.com",
            "openai_compat": "https://api.openai.com/v1",
        }
        fallback_key_vars: dict[ProviderName, str] = {
            "nvidia": "NVIDIA_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "openai_compat": "OPENAI_API_KEY",
        }

        default_model = default_models[provider]
        default_url = default_urls[provider]
        api_key = src.get("AGENT_LLM_API_KEY", "").strip()
        if not api_key:
            api_key = src.get(fallback_key_vars[provider], "").strip()

        raw_thinking = src.get("AGENT_LLM_THINKING", "false").strip().lower()
        thinking = raw_thinking in ("1", "true", "yes", "on")

        return cls(
            llm_provider=provider,
            llm_model=src.get("AGENT_LLM_MODEL", default_model).strip() or default_model,
            llm_api_key=api_key,
            llm_base_url=(
                src.get("AGENT_LLM_BASE_URL", default_url).strip().rstrip("/") or default_url
            ),
            llm_temperature=float(src.get("AGENT_LLM_TEMPERATURE", "0.0")),
            llm_thinking=thinking,
            max_steps=int(src.get("AGENT_MAX_STEPS", "30")),
            max_replans=int(src.get("AGENT_MAX_REPLANS", "2")),
            max_code_repairs=int(src.get("AGENT_MAX_CODE_REPAIRS", "3")),
            max_llm_calls=int(src.get("AGENT_MAX_LLM_CALLS", "30")),
            max_wall_seconds=float(src.get("AGENT_MAX_WALL_SECONDS", "300.0")),
            max_download_mb=float(src.get("AGENT_MAX_DOWNLOAD_MB", "25.0")),
            tool_timeout_s=float(src.get("AGENT_TOOL_TIMEOUT_S", "30.0")),
            sandbox_timeout_s=float(src.get("AGENT_SANDBOX_TIMEOUT_S", "30.0")),
            runs_dir=Path(src.get("AGENT_RUNS_DIR", "runs")),
        )
