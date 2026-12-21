from __future__ import annotations

import json

import pytest

from tek_core.capabilities import CapabilityLevel, Feature, ProviderCapabilities
from tek_controller.descriptor import DescriptorError, parse_descriptor


def descriptor(environment=None, url="https://host.example/tek/viewer"):
    body = {
        "schema": "ten.session.v9", "protocol": "ten/9",
        "session_id": "s_ENV001", "created_at": "2026-12-10T10:00:00Z",
        "expires_at": "2099-12-10T22:00:00Z", "runtime_version": "9.0.0",
        "secret_fingerprint": "9f2c1a7b",
        "display": {"transport": "vnc", "url": url, "password_scheme": "hkdf-sha256/v1", "geometry": [1280, 800]},
        "resources": {"vcpu": 2, "ram_mb": 4096, "disk_gb": 40, "guest_disk_gb": 20},
        "guest": {"os": "alpine", "state": "booting"},
    }
    if environment is not None:
        body["environment"] = environment
    return json.dumps(body)


def test_old_descriptors_without_environment_remain_valid():
    parsed = parse_descriptor(descriptor())
    assert parsed.environment is None
    assert parsed.resources.guest_disk_gb == 20
    assert parsed.guest.state == "booting"


def test_environment_is_typed_with_partial_capabilities():
    environment = ProviderCapabilities(
        "remote-x", "Remote X", resources={"cpu": 4},
        features={"kvm": "unavailable", "tcg": "available"},
    ).to_dict()
    parsed = parse_descriptor(descriptor(environment))
    assert parsed.environment.provider_id == "remote-x"
    assert parsed.environment.resources["cpu"] == 4
    assert parsed.environment.level(Feature.KVM) is CapabilityLevel.UNAVAILABLE
    assert parsed.environment.supports(Feature.TCG)


def test_invalid_environment_is_rejected_without_echoing_credentials():
    with pytest.raises(DescriptorError) as exc:
        parse_descriptor(descriptor({"provider": {"id": "x", "name": "X"}, "features": {"kvm": "secret-yes"}}))
    assert exc.value.code == "INVALID_FIELD"
    assert "secret-yes" not in exc.value.message


def test_loopback_relay_display_url_is_allowed_but_public_http_is_not():
    parsed = parse_descriptor(descriptor(url="http://127.0.0.1:16080/tek/viewer"))
    assert parsed.display.url.startswith("http://127.0.0.1")
    with pytest.raises(DescriptorError) as exc:
        parse_descriptor(descriptor(url="http://host.example/tek/viewer"))
    assert exc.value.code == "INSECURE_TRANSPORT"
