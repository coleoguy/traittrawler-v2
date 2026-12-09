"""Local Apple Silicon (MLX-LM / MLX-VLM / Ollama / LM Studio / LAN Mac) provider."""

from __future__ import annotations

import base64
import json
import platform
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from traittrawler.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderMode,
    ProviderStatus,
)


class LocalHardwareInfo(BaseModel):
    os_name: str
    arch: str
    cpu_brand: str
    memory_gb: float
    has_ollama: bool
    has_mlx_lm: bool


def detect_local_hardware() -> LocalHardwareInfo:
    """Detect Apple Silicon / host CPU, RAM, and installed local LLM runtimes."""
    cpu_brand = platform.processor() or "unknown"
    mem_gb = 0.0
    if platform.system() == "Darwin":
        try:
            cpu_brand = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=3
            ).strip()
            mem_bytes = int(
                subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()
            )
            mem_gb = round(mem_bytes / (1024**3), 1)
        except Exception:
            pass

    has_mlx = shutil.which("mlx_lm.server") is not None
    if not has_mlx:
        try:
            import importlib.util

            has_mlx = importlib.util.find_spec("mlx_lm") is not None
        except Exception:
            has_mlx = False

    return LocalHardwareInfo(
        os_name=platform.system(),
        arch=platform.machine(),
        cpu_brand=cpu_brand,
        memory_gb=mem_gb,
        has_ollama=shutil.which("ollama") is not None,
        has_mlx_lm=has_mlx,
    )


class LocalOpenAIProvider(ModelProvider):
    """Connects to mlx_lm.server, Ollama (/v1), LM Studio, or a LAN helper Mac at $0 cost."""

    def __init__(
        self,
        *,
        provider_id: str = "local_mlx",
        base_url: str = "http://127.0.0.1:8080/v1",
        model_id: str = "mlx-community/Qwen2.5-32B-Instruct-4bit",
        timeout: float = 180.0,
    ) -> None:
        self.provider_id = provider_id
        self.provider_mode = ProviderMode.LOCAL_OPENAI_HTTP
        self.base_url = base_url.rstrip("/")
        self.model_id = model_id
        self.timeout = timeout

    def health_check(self) -> ProviderStatus:
        try:
            with httpx.Client(timeout=5.0) as client:
                r = client.get(f"{self.base_url}/models")
                r.raise_for_status()
                data = r.json()
                models = [m.get("id", "") for m in data.get("data", []) if m.get("id")]
                return ProviderStatus(
                    provider_id=self.provider_id,
                    provider_mode=self.provider_mode,
                    status="available",
                    detail=f"Reachable at {self.base_url}",
                    models=models,
                )
        except Exception as exc:
            return ProviderStatus(
                provider_id=self.provider_id,
                provider_mode=self.provider_mode,
                status="unreachable",
                detail=f"{self.base_url} not reachable ({exc.__class__.__name__})",
            )

    def complete(self, request: ModelRequest) -> ModelResponse:
        t0 = time.perf_counter()
        if request.image_paths:
            user_content: Any = [{"type": "text", "text": request.user_prompt}]
            for img_p in request.image_paths:
                b64 = base64.b64encode(Path(img_p).read_bytes()).decode("ascii")
                user_content.append(
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                )
        else:
            user_content = request.user_prompt

        payload: dict[str, Any] = {
            "model": self.model_id,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if request.json_schema is not None:
            payload["response_format"] = {"type": "json_object"}

        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(f"{self.base_url}/chat/completions", json=payload)
            r.raise_for_status()
            data = r.json()

        raw_text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        parsed = None
        if request.json_schema is not None:
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError:
                parsed = None

        return ModelResponse(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            model_id=self.model_id,
            raw_text=raw_text,
            parsed_json=parsed,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            estimated_cost_usd=0.0,
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
        )
