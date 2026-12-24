"""Provider-independence guarantees for TEN Core.

TEN Core must work for any notebook host: no provider SDK imports, no
provider paths, and adding an adapter must never require a Core change.
The scans below are static audit tests — they fail if a provider-specific
dependency reappears in product code.
"""
from __future__ import annotations

from pathlib import Path

from tek_core.capabilities import CapabilityLevel, Feature, ProviderCapabilities
from tek_core.providers import (
    NotebookProviderAdapter,
    ProviderAdapter,
    ProviderError,
    ProviderInfo,
    ProviderRegistry,
)

CORE_ROOT = Path(__file__).resolve().parents[1] / "tek_core"

FORBIDDEN_TOKENS = (
    "kaggle_secrets",
    "UserSecretsClient",
    "google.colab",
    "/kaggle",
    "import oci",
    "oci.core.",
)


def _product_files():
    return sorted(CORE_ROOT.rglob("*.py"))


def test_core_product_code_has_no_provider_sdk_or_provider_paths():
    offenders = []
    for path in _product_files():
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_TOKENS:
            if token in text:
                offenders.append(f"{path.relative_to(CORE_ROOT)}: {token}")
    assert offenders == [], f"TEN Core must not depend on a provider: {offenders}"


def test_feature_enum_covers_the_provider_compatibility_domains():
    # Domains required by the Provider Compatibility Layer contract.
    required = {
        "cpu", "ram", "root",
        "disk", "temp_storage", "persistent_storage",
        "qemu", "kvm", "tcg",
        "inbound_network", "outbound_network", "ports", "tunnel",
        "package_install", "background_processes",
        "session_persistence", "secret_storage",
        "gpu", "api", "execution",
    }
    present = {feature.value for feature in Feature}
    missing = required - present
    assert missing == set(), f"capability domains missing from Feature: {missing}"


def test_registering_a_new_adapter_never_requires_a_core_change():
    class MockHostAdapter(ProviderAdapter):
        def __init__(self):
            super().__init__(
                ProviderInfo("mock-host", "Mock Notebook Host", "manual-notebook")
            )

        def inspect(self) -> ProviderCapabilities:
            return ProviderCapabilities(
                provider_id="mock-host",
                display_name="Mock Notebook Host",
                execution_method="manual-notebook",
                features={
                    Feature.QEMU: CapabilityLevel.AVAILABLE,
                    Feature.SESSION_PERSISTENCE: CapabilityLevel.UNKNOWN,
                },
                limitations=("observed by the mock adapter only",),
            )

        def execute(self, request):  # pragma: no cover - interface completeness
            raise ProviderError("MANUAL_EXECUTION_REQUIRED", "manual cell")

    registry = ProviderRegistry()
    registry.register(MockHostAdapter())
    adapter = registry.get("mock-host")
    caps = adapter.inspect()
    assert caps.supports(Feature.QEMU)
    # Unknown stays unknown — never inferred as support.
    assert not caps.supports(Feature.SESSION_PERSISTENCE)
    assert "mock-host" in registry.names()

    # Double registration is refused unless explicitly replacing.
    try:
        registry.register(MockHostAdapter())
    except ProviderError as exc:
        assert exc.code == "PROVIDER_ALREADY_REGISTERED"
    else:  # pragma: no cover - defensive
        raise AssertionError("duplicate registration must fail")


def test_shipped_notebook_adapter_is_provider_neutral():
    adapter = NotebookProviderAdapter("notebook", "Any Jupyter Notebook")
    caps = adapter.inspect()
    assert caps.execution_method == "manual-notebook"
    # No capability may be claimed as available without observation.
    assert not caps.supports(Feature.KVM)
    assert not caps.supports(Feature.QEMU)
    assert caps.level(Feature.EXECUTION) is CapabilityLevel.MANUAL


def test_unknown_capabilities_are_never_treated_as_support():
    caps = ProviderCapabilities(
        provider_id="x", display_name="X",
        features={Feature.PERSISTENT_STORAGE: CapabilityLevel.UNKNOWN},
    )
    assert not caps.supports(Feature.PERSISTENT_STORAGE)
    assert caps.level(Feature.TUNNEL) is CapabilityLevel.UNKNOWN  # absent = unknown
