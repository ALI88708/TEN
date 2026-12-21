"""Adapter for hosted notebooks whose execution mechanism is a user-run cell.

This is deliberately generic: it does not assume Kaggle, an API, SSH, Docker, or
any resource value. Runtime-reported capabilities replace these unknowns after
the environment is actually inspected.
"""
from __future__ import annotations

from ..capabilities import CapabilityLevel, Feature, ProviderCapabilities
from ..tuel import ExecutionRequest, ExecutionResult
from .base import ProviderAdapter, ProviderError, ProviderInfo


class NotebookProviderAdapter(ProviderAdapter):
    def __init__(self, provider_id: str, display_name: str) -> None:
        super().__init__(ProviderInfo(provider_id, display_name, "manual-notebook"))

    def inspect(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.info.provider_id,
            self.info.display_name,
            execution_method="manual-notebook",
            features={
                Feature.API: CapabilityLevel.MANUAL,
                Feature.EXECUTION: CapabilityLevel.MANUAL,
            },
            limitations=(
                "The user runs the runtime in a provider notebook cell; no launch API is assumed.",
                "Resources and virtualization are unknown until the runtime reports them.",
            ),
        )

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        raise ProviderError(
            "MANUAL_EXECUTION_REQUIRED",
            f"{self.info.display_name} requires a manually run notebook cell; "
            "there is no provider execution API configured.",
        )
