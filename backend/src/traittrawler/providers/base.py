"""Uniform ModelProvider contract, role enums, and quota/budget error types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ProviderMode(str, Enum):
    LOCAL_OPENAI_HTTP = "local_openai_http"  # MLX-LM server, Ollama, LM Studio, LAN Mac
    CLI_SUBSCRIPTION = "cli_subscription"    # claude, codex, gemini official OAuth CLIs
    CLOUD_API = "cloud_api"                  # Anthropic, OpenAI, Gemini, Bedrock, OpenRouter


class PipelineRole(str, Enum):
    TRIAGE = "triage"
    EXTRACTOR_A = "extractor_a"
    EXTRACTOR_B = "extractor_b"
    FIGURE_VISION = "figure_vision"
    ADJUDICATOR = "adjudicator"
    RULEBOOK_MINER = "rulebook_miner"


class QuotaExceededError(RuntimeError):
    """Raised when a subscription CLI or API hits a rolling quota / rate limit."""


class BudgetExceededError(RuntimeError):
    """Raised when a project exceeds its configured hard USD budget cap."""


class ModelRequest(BaseModel):
    system_prompt: str
    user_prompt: str
    json_schema: dict[str, Any] | None = None
    image_paths: list[str] = Field(default_factory=list)
    temperature: float = 0.0
    max_tokens: int = 4096


class ModelResponse(BaseModel):
    provider_id: str
    provider_mode: ProviderMode
    model_id: str
    raw_text: str
    parsed_json: dict[str, Any] | list[Any] | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0


class ProviderStatus(BaseModel):
    provider_id: str
    provider_mode: ProviderMode
    status: str  # available, needs_auth, not_installed, unreachable, error
    detail: str = ""
    models: list[str] = Field(default_factory=list)


class ModelProvider(ABC):
    provider_id: str
    provider_mode: ProviderMode
    model_id: str

    @abstractmethod
    def health_check(self) -> ProviderStatus:
        """Check whether this provider is installed, reachable, and authenticated."""

    @abstractmethod
    def complete(self, request: ModelRequest) -> ModelResponse:
        """Execute a single prompt request and return structured output."""
