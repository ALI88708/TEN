"""Provider capability discovery for SENTRY."""
from __future__ import annotations

from tek_runtime.sentry.capabilities import detect_capabilities


def test_non_linux_is_explicitly_unsupported():
    result = detect_capabilities(system="Windows")
    assert result.mode == "unsupported"
    assert result.full_secure_egress is False


def test_root_without_cap_net_admin_is_not_full_support(tmp_path):
    result = detect_capabilities(
        system="Linux", euid=0, cap_eff=0,
        which=lambda name: f"/sbin/{name}",
        exists=lambda path: True,
    )
    assert result.mode == "isolated_only"
    assert "CAP_NET_ADMIN" in " ".join(result.missing)


def test_cap_net_admin_is_required_even_without_root(tmp_path):
    result = detect_capabilities(
        system="Linux", euid=1000, cap_eff=1 << 12,
        which=lambda name: f"/sbin/{name}", exists=lambda path: True,
    )
    assert result.full_secure_egress is True
    assert result.mode == "full_secure_egress_available"


def test_missing_tools_or_tun_isolated_not_protected():
    result = detect_capabilities(
        system="Linux", euid=0, cap_eff=1 << 12,
        which=lambda name: None if name == "dnsmasq" else f"/sbin/{name}",
        exists=lambda path: path != "/dev/net/tun",
    )
    assert result.full_secure_egress is False
    assert "dnsmasq" in result.missing
    assert "/dev/net/tun" in result.missing


def test_capability_status_is_serializable_without_provider_assumptions():
    result = detect_capabilities(system="Linux", euid=1000, cap_eff=0,
                                 which=lambda name: None, exists=lambda path: False)
    data = result.as_dict()
    assert data["mode"] == "isolated_only"
    assert data["provider"] == "runtime-observed"
    assert data["cap_net_admin"] is False
