"""Base interfaces for agent tools."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel

from agent.config import Settings
from agent.schemas import ToolName
from agent.tracing import Tracer


@dataclass
class ToolContext:
    """Per-run execution context passed into every tool invocation."""

    run_dir: Path
    settings: Settings
    tracer: Tracer


class Tool(ABC):
    """Abstract base class for all registered tools."""

    name: ClassVar[ToolName]
    description: ClassVar[str]
    args_model: ClassVar[type[BaseModel]]

    @abstractmethod
    def run(self, args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
        """Execute the tool with validated arguments; raise AgentError on failure."""
