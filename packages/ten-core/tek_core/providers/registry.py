"""Provider registration and lookup, with no provider-specific Core logic."""
from __future__ import annotations

from .base import ProviderAdapter, ProviderError


class ProviderRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}

    def register(self, adapter: ProviderAdapter, *, replace: bool = False) -> None:
        provider_id = adapter.info.provider_id
        if provider_id in self._adapters and not replace:
            raise ProviderError(
                "PROVIDER_ALREADY_REGISTERED",
                f"Provider {provider_id!r} is already registered.",
            )
        self._adapters[provider_id] = adapter

    def get(self, provider_id: str) -> ProviderAdapter:
        try:
            return self._adapters[provider_id]
        except KeyError:
            raise ProviderError(
                "PROVIDER_NOT_FOUND", f"Provider {provider_id!r} is not registered.",
            ) from None

    def names(self) -> tuple[str, ...]:
        return tuple(self._adapters)
