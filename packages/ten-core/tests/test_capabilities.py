from __future__ import annotations

import json

from tek_core.capabilities import CapabilityLevel, Feature, ProviderCapabilities


def test_unknown_capabilities_are_not_misreported_as_supported():
    caps = ProviderCapabilities(provider_id="example", display_name="Example")
    assert caps.level(Feature.KVM) is CapabilityLevel.UNKNOWN
    assert not caps.supports(Feature.KVM)
    assert caps.resources == {}


def test_partial_compatibility_supports_degraded_but_not_manual_or_unavailable():
    caps = ProviderCapabilities(
        provider_id="example",
        display_name="Example",
        features={
            Feature.TCG: CapabilityLevel.AVAILABLE,
            Feature.KVM: CapabilityLevel.UNAVAILABLE,
            Feature.TUNNEL: CapabilityLevel.DEGRADED,
            Feature.API: CapabilityLevel.MANUAL,
        },
    )
    assert caps.supports(Feature.TCG)
    assert caps.supports(Feature.TUNNEL)
    assert not caps.supports(Feature.KVM)
    assert not caps.supports(Feature.API)


def test_json_round_trip_preserves_resources_details_and_limitations():
    original = ProviderCapabilities(
        provider_id="notebook-x",
        display_name="Notebook X",
        execution_method="manual-notebook",
        resources={"cpu": 4, "ram_bytes": 8 * 1024**3, "gpu": None},
        features={"kvm": "unavailable", "tcg": "available", "storage": "manual"},
        details={"network": {"outbound": "available"}, "tools": {"qemu": "/usr/bin/qemu-system-x86_64"}},
        limitations=("No inbound listener is assumed.",),
    )
    encoded = json.dumps(original.to_dict())
    restored = ProviderCapabilities.from_dict(json.loads(encoded))
    assert restored == original
    assert restored.to_dict()["schema"] == "ten.capabilities.v1"
    assert restored.to_dict()["features"]["tcg"] == "available"


def test_input_mappings_are_copied_and_output_is_detached():
    resources = {"cpu": 2}
    features = {"tcg": CapabilityLevel.AVAILABLE}
    caps = ProviderCapabilities("p", "Provider", resources=resources, features=features)
    resources["cpu"] = 99
    features["tcg"] = CapabilityLevel.UNAVAILABLE
    assert caps.resources["cpu"] == 2
    assert caps.supports("tcg")
    exported = caps.to_dict()
    exported["resources"]["cpu"] = 100
    exported["features"]["tcg"] = "unavailable"
    assert caps.resources["cpu"] == 2
    assert caps.supports("tcg")


def test_from_dict_rejects_invalid_shape_and_feature_levels():
    for raw in ([], {"provider": {}}, {"provider": {"id": "x"}, "features": {"kvm": "yes"}}):
        try:
            ProviderCapabilities.from_dict(raw)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid capabilities: {raw!r}")
