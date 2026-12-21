from __future__ import annotations

from tek_core.capabilities import CapabilityLevel, Feature, ProviderCapabilities
from tek_runtime import detect

GiB = 1024**3


def test_environment_capabilities_use_actual_resources_not_provider_defaults():
    facts = {"cpu": 4, "ram_bytes": 8 * GiB, "disk_free_bytes": 90 * GiB, "has_kvm": False}
    tools = {"qemu-system-x86_64": "/usr/bin/qemu-system-x86_64", "websockify": "/usr/bin/websockify"}
    caps = detect.environment_capabilities(
        facts=facts, which=tools.get, kvm_check=lambda: False, root=False,
    )
    assert isinstance(caps, ProviderCapabilities)
    assert caps.resources["cpu"] == 4
    assert caps.resources["ram_bytes"] == 8 * GiB
    assert caps.resources["disk_free_bytes"] == 90 * GiB
    assert caps.level(Feature.KVM) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.TCG) is CapabilityLevel.AVAILABLE
    assert caps.level(Feature.QEMU) is CapabilityLevel.AVAILABLE
    assert caps.level(Feature.ROOT) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.OUTBOUND_NETWORK) is CapabilityLevel.UNKNOWN
    assert caps.level(Feature.TUNNEL) is CapabilityLevel.UNKNOWN, "a tunnel binary is not proof of connectivity"
    assert caps.details["tools"]["qemu-system-x86_64"].endswith("qemu-system-x86_64")


def test_missing_qemu_is_reported_unavailable_not_assumed_installable():
    caps = detect.environment_capabilities(
        facts={"cpu": 1, "ram_bytes": GiB, "disk_free_bytes": GiB, "has_kvm": True},
        which=lambda name: None, kvm_check=lambda: True, root=False,
    )
    assert caps.level(Feature.QEMU) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.TCG) is CapabilityLevel.UNAVAILABLE
    assert caps.level(Feature.KVM) is CapabilityLevel.AVAILABLE
    assert any("qemu" in item.lower() for item in caps.limitations)


def test_linux_isolation_discovery_uses_observed_kernel_interfaces():
    observed = {
        "/proc/self/ns",
        "/sys/fs/cgroup",
        "/proc/sys/kernel/seccomp/actions_avail",
    }
    isolation = detect.isolation_capabilities(
        system="Linux", exists=lambda path: path in observed,
    )
    assert isolation == {
        "namespaces": "available",
        "cgroups": "available",
        "seccomp": "available",
    }


def test_non_linux_isolation_is_unknown_not_unsupported():
    isolation = detect.isolation_capabilities(system="Windows", exists=lambda path: False)
    assert set(isolation.values()) == {"unknown"}


def test_sentry_is_part_of_the_existing_capability_model():
    caps = detect.environment_capabilities(
        facts={"cpu": 2, "ram_bytes": 1024, "disk_free_bytes": 2048},
        which=lambda name: None,
        sentry={"mode": "isolated_only", "missing": ["CAP_NET_ADMIN"]},
    )
    assert caps.details["sentry"]["mode"] == "isolated_only"
    assert caps.details["sentry"]["missing"] == ["CAP_NET_ADMIN"]


def test_capabilities_include_platform_and_applied_security_profile():
    caps = detect.environment_capabilities(
        facts={"cpu": 2, "ram_bytes": 2 * GiB, "disk_free_bytes": 4 * GiB, "has_kvm": False},
        which=lambda name: None,
        kvm_check=lambda: False,
        root=False,
        system="Linux",
        architecture="x86_64",
        security_profile={
            "network": "restricted",
            "qemu_sandbox": {"requested": True, "accepted_by_qemu": True},
        },
    )
    assert caps.details["platform"] == {"os": "Linux", "architecture": "x86_64"}
    assert caps.details["security_profile"]["network"] == "restricted"
    assert caps.details["security_profile"]["qemu_sandbox"]["accepted_by_qemu"] is True


def test_capabilities_round_trip_through_descriptor_safe_json(monkeypatch):
    # On POSIX the runtime auto-probes os.geteuid(), so root=None would be
    # resolved to a real observation. Remove the probe to simulate a platform
    # where root status cannot be observed -> it must stay UNKNOWN.
    import os as _os
    if hasattr(_os, "geteuid"):
        monkeypatch.delattr(_os, "geteuid")
    caps = detect.environment_capabilities(
        facts={"cpu": 2, "ram_bytes": 2 * GiB, "disk_free_bytes": 4 * GiB, "has_kvm": False},
        which=lambda name: None, kvm_check=lambda: False, root=None,
    )
    restored = ProviderCapabilities.from_dict(caps.to_dict())
    assert restored == caps
    assert restored.level(Feature.ROOT) is CapabilityLevel.UNKNOWN
