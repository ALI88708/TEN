"""Runtime-observed SENTRY capabilities, never provider-name assumptions."""
from __future__ import annotations

import os
import platform
import shutil
from dataclasses import dataclass

_CAP_NET_ADMIN = 12


def _process_capabilities() -> int:
    try:
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("CapEff:"):
                    return int(line.split()[1], 16)
    except (OSError, ValueError, IndexError):
        pass
    return 0


@dataclass(frozen=True, slots=True)
class SentryCapabilities:
    mode: str
    root: bool
    cap_net_admin: bool
    namespaces: bool
    routing: bool
    tap: bool
    nftables: bool
    dnsmasq: bool
    ipv6_management: bool
    missing: tuple[str, ...] = ()

    @property
    def full_secure_egress(self) -> bool:
        return self.mode == "full_secure_egress_available"

    def as_dict(self) -> dict:
        return {
            "provider": "runtime-observed",
            "mode": self.mode,
            "root": self.root,
            "cap_net_admin": self.cap_net_admin,
            "namespaces": self.namespaces,
            "routing": self.routing,
            "tap": self.tap,
            "nftables": self.nftables,
            "dnsmasq": self.dnsmasq,
            "ipv6_management": self.ipv6_management,
            "missing": list(self.missing),
        }


def detect_capabilities(
    *,
    system: str | None = None,
    euid: int | None = None,
    cap_eff: int | None = None,
    which=None,
    exists=None,
) -> SentryCapabilities:
    system = system or platform.system()
    which = which or shutil.which
    exists = exists or os.path.exists
    if system != "Linux":
        return SentryCapabilities(
            mode="unsupported", root=False, cap_net_admin=False,
            namespaces=False, routing=False, tap=False, nftables=False,
            dnsmasq=False, ipv6_management=False, missing=("Linux",),
        )
    if euid is None and hasattr(os, "geteuid"):
        euid = os.geteuid()
    cap_eff = _process_capabilities() if cap_eff is None else cap_eff
    cap_net_admin = bool(cap_eff & (1 << _CAP_NET_ADMIN))
    namespaces = bool(exists("/proc/self/ns"))
    routing = bool(exists("/proc/sys/net/ipv4/ip_forward"))
    tap = bool(exists("/dev/net/tun"))
    nft = which("nft") is not None
    dnsmasq = which("dnsmasq") is not None
    ip = which("ip") is not None
    ipv6_management = bool(exists("/proc/sys/net/ipv6/conf"))
    missing = []
    if not cap_net_admin:
        missing.append("CAP_NET_ADMIN")
    if not ip:
        missing.append("ip")
    if not nft:
        missing.append("nftables")
    if not dnsmasq:
        missing.append("dnsmasq")
    if not routing:
        missing.append("IPv4 forwarding sysctl")
    if not tap:
        missing.append("/dev/net/tun")
    full = not missing
    return SentryCapabilities(
        mode="full_secure_egress_available" if full else "isolated_only",
        root=euid == 0, cap_net_admin=cap_net_admin, namespaces=namespaces,
        routing=routing, tap=tap, nftables=nft, dnsmasq=dnsmasq,
        ipv6_management=ipv6_management, missing=tuple(missing),
    )
