"""Provider Compatibility Layer adapters and registry."""
from .base import ProviderAdapter, ProviderError, ProviderInfo
from .notebook import NotebookProviderAdapter
from .registry import ProviderRegistry
from .ssh import SSHProviderAdapter

__all__ = [
    "ProviderAdapter", "ProviderError", "ProviderInfo",
    "NotebookProviderAdapter", "ProviderRegistry", "SSHProviderAdapter",
]
