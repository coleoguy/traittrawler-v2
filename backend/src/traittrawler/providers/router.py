"""Role-based Universal Model Router with budget caps and quota-aware failover."""

from __future__ import annotations

from dataclasses import dataclass, field

from traittrawler.providers.base import (
    BudgetExceededError,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    PipelineRole,
    ProviderStatus,
    QuotaExceededError,
)


@dataclass
class RouteEntry:
    primary: ModelProvider
    fallbacks: list[ModelProvider] = field(default_factory=list)


class UniversalModelRouter:
    """Routes pipeline stages across Local MLX, Subscription CLIs, and Cloud APIs."""

    def __init__(self, *, budget_limit_usd: float | None = None) -> None:
        self.budget_limit_usd = budget_limit_usd
        self.total_spent_usd: float = 0.0
        self.routes: dict[PipelineRole, RouteEntry] = {}

    def assign(
        self,
        role: PipelineRole,
        primary: ModelProvider,
        *,
        fallbacks: list[ModelProvider] | None = None,
    ) -> None:
        self.routes[role] = RouteEntry(primary=primary, fallbacks=list(fallbacks or []))

    def health_report(self) -> dict[str, ProviderStatus]:
        seen: dict[str, ProviderStatus] = {}
        for entry in self.routes.values():
            for prov in [entry.primary, *entry.fallbacks]:
                if prov.provider_id not in seen:
                    seen[prov.provider_id] = prov.health_check()
        return seen

    def invoke(self, role: PipelineRole, request: ModelRequest) -> ModelResponse:
        if role not in self.routes:
            raise KeyError(f"No model provider assigned for pipeline role {role.value!r}.")

        if self.budget_limit_usd is not None and self.total_spent_usd >= self.budget_limit_usd:
            raise BudgetExceededError(
                f"Project API budget cap reached (${self.total_spent_usd:.4f} >= ${self.budget_limit_usd:.2f})."
            )

        entry = self.routes[role]
        chain = [entry.primary, *entry.fallbacks]
        last_quota_err: QuotaExceededError | None = None

        for provider in chain:
            try:
                resp = provider.complete(request)
                self.total_spent_usd = round(self.total_spent_usd + resp.estimated_cost_usd, 6)
                return resp
            except QuotaExceededError as exc:
                last_quota_err = exc
                continue

        assert last_quota_err is not None
        raise last_quota_err
