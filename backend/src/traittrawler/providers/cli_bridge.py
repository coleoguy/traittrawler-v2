"""Official subscription-backed OAuth CLI bridges (claude, codex, gemini) with quota pacing."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from typing import Any

from traittrawler.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderMode,
    ProviderStatus,
    QuotaExceededError,
)

_QUOTA_PATTERNS = re.compile(
    r"(rate.?limit|quota|usage.?limit|too many requests|429|limit reached|try again later)",
    re.I,
)

CLI_SPECS: dict[str, dict[str, Any]] = {
    "claude": {
        "binary": "claude",
        "plan_hint": "Claude Max / Pro (OAuth via Claude Code CLI)",
        "default_model": "claude-opus-4",
    },
    "codex": {
        "binary": "codex",
        "plan_hint": "ChatGPT Pro / Plus (OAuth via OpenAI Codex CLI)",
        "default_model": "gpt-5",
    },
    "gemini": {
        "binary": "gemini",
        "plan_hint": "Google AI Pro / Ultra (OAuth via Gemini CLI)",
        "default_model": "gemini-2.5-pro",
    },
}


def detect_installed_clis() -> list[ProviderStatus]:
    """Detect whether official claude, codex, and gemini CLIs are installed on PATH."""
    statuses: list[ProviderStatus] = []
    for key, spec in CLI_SPECS.items():
        path = shutil.which(spec["binary"])
        if path:
            statuses.append(
                ProviderStatus(
                    provider_id=f"cli_{key}",
                    provider_mode=ProviderMode.CLI_SUBSCRIPTION,
                    status="available",
                    detail=f"Found {path} — {spec['plan_hint']}",
                    models=[spec["default_model"]],
                )
            )
        else:
            statuses.append(
                ProviderStatus(
                    provider_id=f"cli_{key}",
                    provider_mode=ProviderMode.CLI_SUBSCRIPTION,
                    status="not_installed",
                    detail=f"Binary `{spec['binary']}` not found on PATH ({spec['plan_hint']})",
                )
            )
    return statuses


class OfficialCLIBridgeProvider(ModelProvider):
    """Invokes an already-authenticated official vendor CLI with quota-aware pacing."""

    def __init__(
        self,
        *,
        cli_kind: str,  # "claude" | "codex" | "gemini"
        model_id: str | None = None,
        min_interval_seconds: float = 2.0,
        timeout: float = 180.0,
    ) -> None:
        if cli_kind not in CLI_SPECS:
            raise ValueError(f"Unsupported CLI bridge kind: {cli_kind!r}")
        self.cli_kind = cli_kind
        self.binary = CLI_SPECS[cli_kind]["binary"]
        self.provider_id = f"cli_{cli_kind}"
        self.provider_mode = ProviderMode.CLI_SUBSCRIPTION
        self.model_id = model_id or CLI_SPECS[cli_kind]["default_model"]
        self.min_interval_seconds = min_interval_seconds
        self.timeout = timeout
        self._last_call_ts = 0.0

    def health_check(self) -> ProviderStatus:
        path = shutil.which(self.binary)
        if not path:
            return ProviderStatus(
                provider_id=self.provider_id,
                provider_mode=self.provider_mode,
                status="not_installed",
                detail=f"`{self.binary}` not installed.",
            )
        return ProviderStatus(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            status="available",
            detail=f"Ready via {path}",
            models=[self.model_id],
        )

    def _build_command(self, combined_prompt: str) -> list[str]:
        if self.cli_kind == "claude":
            return [
                self.binary,
                "-p",
                combined_prompt,
                "--output-format",
                "json",
                "--model",
                self.model_id,
            ]
        if self.cli_kind == "codex":
            return [self.binary, "exec", "--model", self.model_id, combined_prompt]
        # gemini CLI
        return [self.binary, "-p", combined_prompt, "--output-format", "json"]

    def complete(self, request: ModelRequest) -> ModelResponse:
        if not shutil.which(self.binary):
            raise FileNotFoundError(f"Official CLI `{self.binary}` is not installed on PATH.")

        # Gentle quota pacing to avoid hitting rolling subscription windows
        elapsed = time.monotonic() - self._last_call_ts
        if self._last_call_ts > 0 and elapsed < self.min_interval_seconds:
            time.sleep(self.min_interval_seconds - elapsed)

        prompt_parts = [f"SYSTEM:\n{request.system_prompt}", f"USER:\n{request.user_prompt}"]
        if request.json_schema is not None:
            prompt_parts.append(
                "Return ONLY valid JSON matching this schema:\n"
                + json.dumps(request.json_schema, indent=2)
            )
        combined = "\n\n".join(prompt_parts)

        t0 = time.perf_counter()
        self._last_call_ts = time.monotonic()
        proc = subprocess.run(
            self._build_command(combined),
            capture_output=True,
            text=True,
            timeout=self.timeout,
            check=False,
        )
        stderr_and_out = f"{proc.stderr}\n{proc.stdout}"
        if proc.returncode != 0:
            if _QUOTA_PATTERNS.search(stderr_and_out):
                raise QuotaExceededError(
                    f"{self.provider_id} hit subscription rate/quota limit: {proc.stderr.strip()[:240]}"
                )
            raise RuntimeError(
                f"{self.provider_id} exited with code {proc.returncode}: {proc.stderr.strip()[:240]}"
            )

        raw_out = proc.stdout.strip()
        parsed: dict[str, Any] | list[Any] | None = None
        try:
            wrapper = json.loads(raw_out)
            if isinstance(wrapper, dict) and "result" in wrapper and isinstance(wrapper["result"], str):
                raw_out = wrapper["result"]
                parsed = json.loads(raw_out)
            else:
                parsed = wrapper
        except json.JSONDecodeError:
            parsed = None

        return ModelResponse(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            model_id=self.model_id,
            raw_text=raw_out,
            parsed_json=parsed,
            estimated_cost_usd=0.0,  # Flat-rate membership
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
        )
