"""OS-Keychain API vault and Cloud Pay-Per-Token / Batch API provider adapters."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import keyring

from traittrawler.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderMode,
    ProviderStatus,
    QuotaExceededError,
)

KEYRING_SERVICE = "traittrawler-v2"

_ENV_FALLBACKS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


class KeychainVault:
    """Stores API keys in the host OS Keychain (macOS Keychain / Windows Credential Manager)."""

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self.service = service

    def set_key(self, vendor: str, api_key: str) -> None:
        keyring.set_password(self.service, vendor.lower(), api_key.strip())

    def get_key(self, vendor: str) -> str | None:
        v = vendor.lower()
        try:
            secret = keyring.get_password(self.service, v)
            if secret:
                return secret
        except Exception:
            pass
        env_name = _ENV_FALLBACKS.get(v)
        return os.environ.get(env_name) if env_name else None

    def delete_key(self, vendor: str) -> None:
        try:
            keyring.delete_password(self.service, vendor.lower())
        except Exception:
            pass

    def has_key(self, vendor: str) -> bool:
        return bool(self.get_key(vendor))


class CloudAPIProvider(ModelProvider):
    """Provider for direct pay-per-token Cloud APIs (Anthropic, OpenAI, Gemini, OpenRouter)."""

    def __init__(
        self,
        *,
        vendor: str,  # anthropic | openai | gemini | openrouter
        model_id: str,
        vault: KeychainVault | None = None,
        input_cost_per_1m: float = 3.0,
        output_cost_per_1m: float = 15.0,
        timeout: float = 120.0,
    ) -> None:
        self.vendor = vendor.lower()
        self.provider_id = f"api_{self.vendor}"
        self.provider_mode = ProviderMode.CLOUD_API
        self.model_id = model_id
        self.vault = vault or KeychainVault()
        self.input_cost_per_1m = input_cost_per_1m
        self.output_cost_per_1m = output_cost_per_1m
        self.timeout = timeout

    def health_check(self) -> ProviderStatus:
        if self.vault.has_key(self.vendor):
            return ProviderStatus(
                provider_id=self.provider_id,
                provider_mode=self.provider_mode,
                status="available",
                detail=f"Key present in OS Keychain/env for {self.vendor}",
                models=[self.model_id],
            )
        return ProviderStatus(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            status="needs_auth",
            detail=f"No API key configured for {self.vendor} in Keychain or environment.",
        )

    def _estimate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return round(
            (prompt_tokens / 1_000_000) * self.input_cost_per_1m
            + (completion_tokens / 1_000_000) * self.output_cost_per_1m,
            6,
        )

    def complete(self, request: ModelRequest) -> ModelResponse:
        api_key = self.vault.get_key(self.vendor)
        if not api_key:
            raise RuntimeError(f"Missing API key for vendor {self.vendor!r}.")

        t0 = time.perf_counter()
        if self.vendor == "anthropic":
            raw_text, p_tok, c_tok = self._call_anthropic(api_key, request)
        elif self.vendor in {"openai", "openrouter"}:
            raw_text, p_tok, c_tok = self._call_openai_compat(api_key, request)
        elif self.vendor == "gemini":
            raw_text, p_tok, c_tok = self._call_gemini(api_key, request)
        else:
            raise ValueError(f"Unsupported cloud vendor: {self.vendor!r}")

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
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            estimated_cost_usd=self._estimate_cost(p_tok, c_tok),
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
        )

    def _call_anthropic(self, api_key: str, req: ModelRequest) -> tuple[str, int, int]:
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        if req.image_paths:
            content: Any = []
            for img_p in req.image_paths:
                b64 = base64.b64encode(Path(img_p).read_bytes()).decode("ascii")
                content.append(
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}}
                )
            content.append({"type": "text", "text": req.user_prompt})
        else:
            content = req.user_prompt
        payload: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": req.max_tokens,
            "temperature": req.temperature,
            "system": req.system_prompt,
            "messages": [{"role": "user", "content": content}],
        }
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
            if r.status_code == 429:
                raise QuotaExceededError("Anthropic API rate limit (429).")
            r.raise_for_status()
            data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return text, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))

    def _call_openai_compat(self, api_key: str, req: ModelRequest) -> tuple[str, int, int]:
        url = (
            "https://openrouter.ai/api/v1/chat/completions"
            if self.vendor == "openrouter"
            else "https://api.openai.com/v1/chat/completions"
        )
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if req.image_paths:
            content: Any = [{"type": "text", "text": req.user_prompt}]
            for img_p in req.image_paths:
                b64 = base64.b64encode(Path(img_p).read_bytes()).decode("ascii")
                content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
        else:
            content = req.user_prompt
        payload: dict[str, Any] = {
            "model": self.model_id,
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
            "messages": [
                {"role": "system", "content": req.system_prompt},
                {"role": "user", "content": content},
            ],
        }
        if req.json_schema is not None:
            payload["response_format"] = {"type": "json_object"}
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(url, headers=headers, json=payload)
            if r.status_code == 429:
                raise QuotaExceededError(f"{self.vendor} API rate limit (429).")
            r.raise_for_status()
            data = r.json()
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))

    def _call_gemini(self, api_key: str, req: ModelRequest) -> tuple[str, int, int]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:generateContent"
        parts: list[dict[str, Any]] = [{"text": req.user_prompt}]
        for img_p in req.image_paths:
            b64 = base64.b64encode(Path(img_p).read_bytes()).decode("ascii")
            parts.append({"inline_data": {"mime_type": "image/png", "data": b64}})
        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": req.system_prompt}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": req.temperature, "maxOutputTokens": req.max_tokens},
        }
        if req.json_schema is not None:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(url, params={"key": api_key}, json=payload)
            if r.status_code == 429:
                raise QuotaExceededError("Gemini API rate limit (429).")
            r.raise_for_status()
            data = r.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        usage = data.get("usageMetadata") or {}
        return text, int(usage.get("promptTokenCount", 0)), int(usage.get("candidatesTokenCount", 0))
