"""Central, provider-independent SENTRY network policy.

Only structured settings enter here. Neither a Controller nor a guest can pass
raw nftables, shell, QEMU, or firewall commands.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field

from .models import SentryError


class SentryPolicyError(SentryError):
    def __init__(self, message: str):
        super().__init__("INVALID_POLICY", message)


# Private, local, management, benchmarking, multicast and reserved destinations.
# Public Internet egress is the default; this is not a website allowlist.
DEFAULT_PROTECTED_IPV4 = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
    "192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15",
    "224.0.0.0/4", "240.0.0.0/4",
)

_NAME = re.compile(r"^[a-z0-9_]{1,32}$")
_TAP = re.compile(r"^[a-z0-9_-]{1,15}$")


@dataclass(frozen=True, slots=True)
class SentryPolicy:
    tcp: bool = True
    udp: bool = True
    quic: bool = True                 # UDP/443 is not specially blocked
    icmp: bool = True
    inbound: bool = False             # immutable in this policy version
    dns_gateway: bool = True          # only the per-VM dnsmasq on TCP/UDP 53
    ipv6: bool = False                # guest IPv6 is disabled + dropped
    extra_protected_networks: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self):
        for name in ("tcp", "udp", "quic", "icmp", "inbound", "dns_gateway", "ipv6"):
            if not isinstance(getattr(self, name), bool):
                raise SentryPolicyError(f"{name} must be a boolean.")
        if self.inbound:
            raise SentryPolicyError("Unsolicited inbound guest traffic is never allowed.")
        if self.ipv6:
            raise SentryPolicyError(
                "SENTRY currently supports fail-closed guest IPv4 only; IPv6 cannot be enabled."
            )
        if not self.dns_gateway:
            raise SentryPolicyError("Disabling the gateway DNS service is not supported.")
        if len(self.extra_protected_networks) > 32:
            raise SentryPolicyError("At most 32 provider-specific protected networks are allowed.")
        for value in self.extra_protected_networks:
            try:
                network = ipaddress.ip_network(value, strict=True)
            except ValueError as exc:
                raise SentryPolicyError(f"Invalid protected network: {value!r}") from exc
            if network.version != 4:
                raise SentryPolicyError("Additional protected networks must be IPv4.")

    @classmethod
    def from_dict(cls, raw: dict) -> "SentryPolicy":
        if not isinstance(raw, dict):
            raise SentryPolicyError("SENTRY policy must be an object.")
        allowed = {
            "tcp", "udp", "quic", "icmp", "dns_gateway", "ipv6",
            "extra_protected_networks",
        }
        unknown = set(raw) - allowed
        if unknown:
            raise SentryPolicyError(
                f"Unknown SENTRY policy field(s): {', '.join(sorted(unknown))}"
            )
        extras = raw.get("extra_protected_networks", ())
        if isinstance(extras, str) or not isinstance(extras, (list, tuple)):
            raise SentryPolicyError("extra_protected_networks must be a list of IPv4 CIDRs.")
        return cls(
            tcp=raw.get("tcp", True), udp=raw.get("udp", True),
            quic=raw.get("quic", True), icmp=raw.get("icmp", True),
            dns_gateway=raw.get("dns_gateway", True), ipv6=raw.get("ipv6", False),
            extra_protected_networks=tuple(extras),
        )

    def protected_networks(self) -> tuple[ipaddress.IPv4Network, ...]:
        networks = ipaddress.collapse_addresses(
            ipaddress.ip_network(value)
            for value in (*DEFAULT_PROTECTED_IPV4, *self.extra_protected_networks)
        )
        return tuple(networks)

    def destination_allowed(self, address) -> bool:
        """IP-layer answer, including after any DNS/rebinding result."""
        address = ipaddress.ip_address(address)
        if address.version == 6:
            return False  # no IPv6 bypass; it is disabled on the guest interface
        return not any(address in network for network in self.protected_networks())

    def nftables_rules(self, *, table: str, tap_name: str, guest_subnet: str) -> str:
        """Render an atomic per-VM ruleset from validated, structured fields."""
        if not _NAME.fullmatch(table):
            raise SentryPolicyError("Invalid SENTRY table name.")
        if not _TAP.fullmatch(tap_name):
            raise SentryPolicyError("Invalid SENTRY TAP name.")
        try:
            subnet = ipaddress.ip_network(guest_subnet, strict=True)
        except ValueError as exc:
            raise SentryPolicyError("Invalid guest subnet.") from exc
        if subnet.version != 4 or subnet.prefixlen != 30:
            raise SentryPolicyError("Each SENTRY guest requires an IPv4 /30 subnet.")
        protected = ", ".join(str(network) for network in self.protected_networks())
        gateway_ip, guest_ip = subnet[1], subnet[2]
        protocols = [
            name for name, enabled in (
                ("tcp", self.tcp), ("udp", self.udp), ("icmp", self.icmp),
            ) if enabled
        ]
        protocol_rule = (
            f"    meta l4proto {{ {', '.join(protocols)} }} accept\n"
            if protocols else ""
        )
        quic_rule = "    udp dport 443 drop\n" if not self.quic else ""
        icmp_input = (
            f"    ip daddr {gateway_ip} icmp type echo-request limit rate 5/second accept\n"
            if self.icmp else ""
        )
        return f"""add table inet {table}
table inet {table} {{
  set protected {{
    type ipv4_addr
    flags interval,auto-merge
    elements = {{ {protected} }}
  }}
  chain input {{
    type filter hook input priority filter; policy accept;
    iifname "{tap_name}" meta nfproto ipv6 drop
    iifname "{tap_name}" jump guest_input
  }}
  chain guest_input {{
    ct state established,related accept
    ip saddr 0.0.0.0 udp dport 67 accept
    ip saddr {guest_ip} udp dport 67 accept
    udp dport 67 drop
    ip saddr != {guest_ip} drop
    ip daddr {gateway_ip} tcp dport 53 accept
    ip daddr {gateway_ip} udp dport 53 accept
{icmp_input}    drop
  }}
  chain forward {{
    type filter hook forward priority filter; policy accept;
    iifname "{tap_name}" meta nfproto ipv6 drop
    iifname "{tap_name}" jump guest_egress
    oifname "{tap_name}" ct state established,related accept
    oifname "{tap_name}" drop
  }}
  chain guest_egress {{
    ip saddr != {guest_ip} drop
    ip daddr @protected drop
    ct state established,related accept
{quic_rule}{protocol_rule}    drop
  }}
  chain postrouting {{
    type nat hook postrouting priority srcnat; policy accept;
    iifname "{tap_name}" ip saddr {guest_ip} oifname != "{tap_name}" masquerade
  }}
}}
"""
