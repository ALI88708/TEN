"""SENTRY policy: public egress without protected-network access."""
from __future__ import annotations

import ipaddress

import pytest

from tek_runtime.sentry.policy import SentryPolicy, SentryPolicyError


@pytest.mark.parametrize("address", [
    "10.0.0.1", "172.16.0.1", "192.168.1.1", "127.0.0.1",
    "169.254.169.254", "169.254.1.1", "100.64.0.1", "224.0.0.1",
    "198.18.0.1", "0.0.0.0", "255.255.255.255",
])
def test_protected_ipv4_destinations_are_denied(address):
    policy = SentryPolicy()
    assert policy.destination_allowed(ipaddress.ip_address(address)) is False


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "203.0.114.1", "151.101.1.1"])
def test_public_ipv4_is_allowed(address):
    assert SentryPolicy().destination_allowed(ipaddress.ip_address(address)) is True


@pytest.mark.parametrize("address", [
    "::1", "fe80::1", "fd00::1", "ff02::1", "2001:db8::1",
])
def test_ipv6_is_never_an_unfiltered_bypass(address):
    assert SentryPolicy().destination_allowed(ipaddress.ip_address(address)) is False


def test_provider_specific_protected_networks_extend_not_replace_defaults():
    policy = SentryPolicy(extra_protected_networks=("198.51.100.0/24",))
    assert policy.destination_allowed(ipaddress.ip_address("198.51.100.7")) is False
    assert policy.destination_allowed(ipaddress.ip_address("10.0.0.1")) is False
    assert policy.destination_allowed(ipaddress.ip_address("8.8.8.8")) is True


def test_policy_rejects_unknown_or_unvalidated_controller_fields():
    with pytest.raises(SentryPolicyError):
        SentryPolicy.from_dict({"raw_nft": "flush ruleset"})
    with pytest.raises(SentryPolicyError):
        SentryPolicy.from_dict({"ipv6": True})
    with pytest.raises(SentryPolicyError):
        SentryPolicy.from_dict({"extra_protected_networks": ["not-a-network"]})


def test_normal_internet_protocols_are_not_reduced_to_a_website_allowlist():
    policy = SentryPolicy()
    assert policy.tcp is True and policy.udp is True
    assert policy.quic is True and policy.icmp is True
    assert policy.inbound is False
    assert policy.dns_gateway is True


def test_nft_policy_covers_host_input_forwarding_ipv6_and_metadata():
    script = SentryPolicy().nftables_rules(
        table="ts_test", tap_name="ts0", guest_subnet="10.128.0.0/30",
    )
    assert "hook input" in script and "hook forward" in script
    assert "169.254.0.0/16" in script and "10.0.0.0/8" in script
    assert "meta nfproto ipv6 drop" in script
    assert "udp dport 67 accept" in script
    assert "udp dport 53 accept" in script and "tcp dport 53 accept" in script
    assert "ct state established,related accept" in script
    assert "masquerade" in script
    assert "hostfwd" not in script and "bridge" not in script
