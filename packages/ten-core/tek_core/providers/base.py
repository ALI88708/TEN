"""Provider adapter contract for the Provider Compatibility Layer."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..capabilities import ProviderCapabilities
from ..tuel import ExecutionRequest, ExecutionResult


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    provider_id: str
    display_name: str
    execution_method: str


class ProviderError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProviderAdapter(ABC):
    """One provider integration. Core talks only to this interface."""

    def __init__(self, info: ProviderInfo) -> None:
        self.info = info

    @abstractmethod
    def inspect(self) -> ProviderCapabilities:
        """Return observed capabilities; unknown values must remain unknown."""

    @abstractmethod
    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        """Execute through TUEL or report a provider-specific ProviderError."""
