"""Provider acceptance suite: one contract, every shipped adapter.

This expands provider acceptance from per-adapter tests to a single
cross-adapter contract. Every adapter exported by ``tek_core.providers``
must satisfy these invariants unchanged, so onboarding the next adapter
means making this file pass — not writing a private test dialect.

The suite is hermetic: no network, no credentials, no local client binaries.
It accepts what is honest (unknown stays unknown, absence fails closed) and
never treats a provider name as evidence of support.
"""
from __future__ import annotations

import pytest

from tek_core.capabilities import CapabilityLevel, Feature
from tek_core.providers import (
    NotebookProviderAdapter,
    OCIProviderAdapter,
    ProviderError,
    ProviderRegistry,
    SSHProviderAdapter,
)
from tek_core.tuel import ExecutionRequest

# Hermetic factories: no local client, no network, no credentials.
ADAPTER_FACTORIES = {
    "notebook": lambda: NotebookProviderAdapter("acc-notebook", "Acceptance Notebook"),
    "ssh": lambda: SSHProviderAdapter(
        "acc-ssh", "Acceptance SSH", host="example.org", ssh_path=None,
    ),
    "oci": lambda: OCIProviderAdapter("acc-oci", "Acceptance OCI", oci_path=None),
}

# Expected fail-closed error code per adapter when its execution client is
# absent (manual notebook cells have no client at all — by design).
EXPECTED_NO_CLIENT_ERROR = {
    "notebook": "MANUAL_EXECUTION_REQUIRED",
    "ssh": "SSH_UNAVAILABLE",
    "oci": "OCI_UNAVAILABLE",
}


@pytest.mark.parametrize("kind", sorted(ADAPTER_FACTORIES))
def test_acceptance_registers_with_stable_identity(kind):
    adapter = ADAPTER_FACTORIES[kind]()
    registry = ProviderRegistry()
    registry.register(adapter)
    assert registry.get(adapter.info.provider_id) is adapter
    assert registry.names() == (adapter.info.provider_id,)
    caps = adapter.inspect()
    assert caps.provider_id == adapter.info.provider_id
    assert caps.display_name == adapter.info.display_name
    assert caps.execution_method == adapter.info.execution_method
    assert adapter.info.provider_id and adapter.info.display_name


@pytest.mark.parametrize("kind", sorted(ADAPTER_FACTORIES))
def test_acceptance_inspection_fabricates_nothing(kind):
    adapter = ADAPTER_FACTORIES[kind]()
    caps = adapter.inspect()
    # No probe has run for any shipped adapter: nothing may be measured.
    assert caps.resources == {}
    # Execution/API support is never available/degraded from a name or a
    # local binary alone (manual counts as not supported by supports()).
    assert not caps.supports(Feature.EXECUTION)
    assert not caps.supports(Feature.API)
    assert caps.level(Feature.EXECUTION) in (
        CapabilityLevel.UNKNOWN,
        CapabilityLevel.UNAVAILABLE,
        CapabilityLevel.MANUAL,
    )
    assert caps.level(Feature.API) in (
        CapabilityLevel.UNKNOWN,
        CapabilityLevel.UNAVAILABLE,
        CapabilityLevel.MANUAL,
    )


@pytest.mark.parametrize("kind", sorted(ADAPTER_FACTORIES))
def test_acceptance_execute_fails_closed_without_client(kind):
    adapter = ADAPTER_FACTORIES[kind]()
    with pytest.raises(ProviderError) as exc:
        adapter.execute(ExecutionRequest(argv=("true",)))
    assert exc.value.code == EXPECTED_NO_CLIENT_ERROR[kind]
    assert exc.value.message


def test_acceptance_all_shipped_adapters_coexist_in_one_registry():
    registry = ProviderRegistry()
    expected_ids = set()
    for factory in ADAPTER_FACTORIES.values():
        adapter = factory()
        registry.register(adapter)
        expected_ids.add(adapter.info.provider_id)
    assert set(registry.names()) == expected_ids
    # Every registered adapter still honors the identity contract.
    for name in registry.names():
        caps = registry.get(name).inspect()
        assert caps.provider_id == name
        assert caps.display_name.strip()
