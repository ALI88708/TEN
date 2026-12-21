"""TEN Core: provider-independent inspection and execution coordination."""
from __future__ import annotations

from .capabilities import ProviderCapabilities
from .providers.base import ProviderAdapter
from .providers.registry import ProviderRegistry
from .tuel import ExecutionRequest, ExecutionResult


class TenCore:
    def __init__(self, registry: ProviderRegistry | None = None) -> None:
        self.registry = registry or ProviderRegistry()

    def register(self, adapter: ProviderAdapter, *, replace: bool = False) -> None:
        self.registry.register(adapter, replace=replace)

    def providers(self) -> tuple[str, ...]:
        return self.registry.names()

    def inspect(self, provider_id: str) -> ProviderCapabilities:
        return self.registry.get(provider_id).inspect()

    def execute(self, provider_id: str, request: ExecutionRequest) -> ExecutionResult:
        return self.registry.get(provider_id).execute(request)
