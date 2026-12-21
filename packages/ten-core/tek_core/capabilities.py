"""Provider-neutral capability representation.

Capabilities are observations, not promises inferred from a provider name. A
missing observation is ``unknown`` and is never treated as support. Partial
compatibility is represented explicitly with ``degraded`` and ``manual``.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping


class CapabilityLevel(StrEnum):
    AVAILABLE = "available"
    DEGRADED = "degraded"
    MANUAL = "manual"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class Feature(StrEnum):
    API = "api"
    BACKGROUND_PROCESSES = "background_processes"
    CPU = "cpu"
    DISK = "disk"
    DOCKER = "docker"
    EXECUTION = "execution"
    GPU = "gpu"
    INBOUND_NETWORK = "inbound_network"
    KVM = "kvm"
    OUTBOUND_NETWORK = "outbound_network"
    PACKAGE_INSTALL = "package_install"
    PERSISTENT_STORAGE = "persistent_storage"
    PORTS = "ports"
    PUBLIC_IP = "public_ip"
    QEMU = "qemu"
    RAM = "ram"
    ROOT = "root"
    SECRET_STORAGE = "secret_storage"
    SESSION_PERSISTENCE = "session_persistence"
    SSH = "ssh"
    TCG = "tcg"
    TEMP_STORAGE = "temp_storage"
    TUNNEL = "tunnel"


_SUPPORTING_LEVELS = frozenset({CapabilityLevel.AVAILABLE, CapabilityLevel.DEGRADED})


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    provider_id: str
    display_name: str
    execution_method: str = "unknown"
    resources: Mapping[str, Any] = field(default_factory=dict)
    features: Mapping[str | Feature, CapabilityLevel | str] = field(default_factory=dict)
    details: Mapping[str, Any] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.provider_id.strip() or not self.display_name.strip():
            raise ValueError("provider_id and display_name are required")
        normalized: dict[str, CapabilityLevel] = {}
        for name, value in dict(self.features).items():
            key = name.value if isinstance(name, Feature) else str(name)
            normalized[key] = value if isinstance(value, CapabilityLevel) else CapabilityLevel(value)
        object.__setattr__(self, "resources", MappingProxyType(deepcopy(dict(self.resources))))
        object.__setattr__(self, "features", MappingProxyType(normalized))
        object.__setattr__(self, "details", MappingProxyType(deepcopy(dict(self.details))))
        object.__setattr__(self, "limitations", tuple(str(item) for item in self.limitations))

    def level(self, feature: str | Feature) -> CapabilityLevel:
        key = feature.value if isinstance(feature, Feature) else str(feature)
        return self.features.get(key, CapabilityLevel.UNKNOWN)

    def supports(self, feature: str | Feature) -> bool:
        return self.level(feature) in _SUPPORTING_LEVELS

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "ten.capabilities.v1",
            "provider": {"id": self.provider_id, "name": self.display_name},
            "execution_method": self.execution_method,
            "resources": deepcopy(dict(self.resources)),
            "features": {name: level.value for name, level in self.features.items()},
            "details": deepcopy(dict(self.details)),
            "limitations": list(self.limitations),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ProviderCapabilities":
        if not isinstance(raw, Mapping):
            raise ValueError("capabilities must be an object")
        provider = raw.get("provider")
        if not isinstance(provider, Mapping):
            raise ValueError("capabilities.provider must be an object")
        provider_id = provider.get("id")
        name = provider.get("name")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ValueError("capabilities.provider.id is required")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("capabilities.provider.name is required")
        resources = raw.get("resources", {})
        features = raw.get("features", {})
        details = raw.get("details", {})
        limitations = raw.get("limitations", [])
        if not all(isinstance(value, Mapping) for value in (resources, features, details)):
            raise ValueError("resources, features, and details must be objects")
        if not isinstance(limitations, list) or not all(isinstance(item, str) for item in limitations):
            raise ValueError("limitations must be a list of strings")
        try:
            return cls(
                provider_id=provider_id,
                display_name=name,
                execution_method=str(raw.get("execution_method", "unknown")),
                resources=resources,
                features=features,
                details=details,
                limitations=tuple(limitations),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid capabilities: {exc}") from exc
