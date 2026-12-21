# TEN SENTRY — Secure Internet with Zero Trust Isolation

## Final design

TEN SENTRY is part of the runtime, not a separate product. The management plane
is unchanged (Controller ↔ AuthProxy ↔ tunnel). Guest traffic uses a separate
per-VM data plane:

```
Guest ↔ unbridged per-VM TAP ↔ nftables INPUT/FORWARD policy ↔ NAT ↔ Internet
                                  └─ per-VM dnsmasq (DHCP + DNS on that TAP only)
```

Each VM gets a unique TAP, table and /30 derived from runtime ID, VM ID and
slot. Setup checks the host routing table for conflicts. No bridge, hostfwd,
guestfwd, provider-specific API, or traffic forwarding through the Controller is
used.

`restrict=off` is **not** used. Unrestricted slirp would expose host services
inside QEMU's own user-mode stack where host netfilter cannot reliably protect
them. If SENTRY cannot be created and verified, QEMU gets the existing
`restrict=on` network instead: the VM can boot, but has no unprotected egress.

## Zero Trust enforcement

The per-VM `inet` table contains:

- INPUT: only DHCP (including initial `0.0.0.0`), exact-gateway TCP/UDP DNS, and
  rate-limited ICMP to the gateway. Other host traffic from the guest TAP drops.
- FORWARD outbound: exact guest source address required; protected destinations
  drop; established/related replies pass; enabled TCP/UDP/ICMP pass; everything
  else drops.
- FORWARD inbound: only established/related replies; unsolicited inbound drops.
- NAT postrouting: exact input TAP and exact guest source address only.
- IPv6: dropped on both guest INPUT and FORWARD, and disabled only on the guest
  TAP. Host IPv6 is untouched.

Protected IPv4 networks include private, loopback, link-local (including
169.254.169.254), CGNAT, provider-custom CIDRs, benchmarking, multicast and
reserved ranges. Sets are normalized and auto-merged. The Controller cannot
supply raw nftables, shell or QEMU commands; `SentryPolicy.from_dict` accepts a
small validated schema only.

## Host, Controller, provider and other VMs

- Host/Controller services are behind the guest INPUT drop, not hidden by port
  changes or by assuming Administrator-in-guest is harmless.
- Provider metadata and internal/private destinations are blocked at IP layer.
  Provider-specific public management addresses need explicit
  `extra_protected_networks`; TEN cannot infer every provider's public control
  addresses.
- Other VMs use private addresses and are blocked by the same policy. Exact TAP
  and source-address checks prevent cross-VM source spoofing and cross-VM NAT.
- VNC/QMP stay loopback management interfaces; no guest display, keyboard,
  mouse, GPU or passthrough setting is changed by SENTRY.

## DNS and normal Internet

A per-VM dnsmasq is bound only to that VM's TAP and supplies DHCP plus gateway
DNS. It uses `--keep-in-foreground`, retaining dnsmasq's normal privilege
dropping. `stop-dns-rebind` is enabled, but the firewall—not DNS—is the actual
isolation boundary: a protected address remains unreachable even if returned by
DNS, a rebinding attempt, DoH, or DoT. Public HTTP/HTTPS, downloads, updates,
TCP, UDP, QUIC and ordinary application traffic are not reduced to a website
allowlist.

## Fail-closed lifecycle

1. Validate policy/capabilities and private state directories.
2. Check subnet conflicts; create TAP, address, MTU and link.
3. Disable guest-interface IPv6 and register forwarding ownership.
4. Apply the atomic nftables ruleset and verify its actual contents.
5. Start the per-VM dnsmasq; re-check TAP, required rules and process health.
6. Only then expose `qemu_argv()` to the session.

Health checks require the actual protected set, guest chains, anti-spoofing,
IPv6 drop, DNS and NAT rules—not merely a table name. The session watchdog also
monitors SENTRY. Failure removes the data path and escalates session shutdown;
it never leaves QEMU marked Protected on an unverified gateway.

Cleanup terminates only the owned dnsmasq (with kill escalation), deletes only
the owned table/TAP, and verifies their absence. Failed cleanup reports
`cleanup-failed` and preserves ownership state for recovery instead of claiming
fail-closed. IPv4 forwarding uses a host-wide locked registry: the last SENTRY
owner restores the previous value. State/config writes are atomic and rooted in
an owner-checked 0700 directory (`/run/ten-sentry` for root, or a per-user temp
directory otherwise).

## Capability discovery

`tek_runtime.sentry.capabilities` observes Linux, CAP_NET_ADMIN, `ip`, nftables,
dnsmasq, `/dev/net/tun`, forwarding and IPv6 sysctls. Results are included in the
existing environment capability model and in the descriptor's
`security_profile.sentry`. Missing root alone is not treated as proof of
CAP_NET_ADMIN. Missing tools may be installed through the existing dependency
installer; capabilities are then re-checked. States remain honest:
`full_secure_egress_available`, `isolated_only`, `unsupported`, `protected`,
`failed`, or `cleanup-failed`.

## Controller

Control Panel adds SENTRY, gateway, firewall, Internet, IPv4, IPv6 and DNS
cards plus a compact provider-limit line. `protected` is displayed only for a
verified active gateway. Failure shows `failed`/`not-verified`/`isolated`, never
a success claim. Provisioning defaults to `network=sentry`; explicit legacy
`restricted` and `none` remain available. Unrestricted `user` is not accepted by
remote provisioning.

## Test evidence

Executed on this Windows machine:

- **54 SENTRY tests passed, 1 real-Linux test skipped** in the SENTRY suite.
- Unit: policy, protected IPv4/IPv6 destinations, protocol switches, capability
  detection, anti-spoofing, subnet allocation, normalized sets.
- Simulated integration: lifecycle, partial initialization, dnsmasq/firewall/
  TAP failures, health flushes, cleanup failures, forwarding ownership, QEMU
  argv, session cleanup and watchdog registration.
- Real Tk: SENTRY status cards and failure/provider-limit display.
- Full regression: **525 runtime tests passed, 41 skipped** and **331 controller
  tests passed, 2 skipped** (see the final report for the exact rerun).

Not executed:

- Real Linux nftables/dnsmasq/TAP integration (`tests/sentry/test_real_linux.py`
  is gated behind `TEN_SENTRY_REAL_TESTS=1`).
- Real VM, Administrator/Root guest attack, provider, tunnel, IPv6 leak,
  VM-to-VM, throughput/latency/packet-loss/CPU, update/download, or game tests.
- Therefore **no before/after performance numbers are claimed**.

## Remaining risks and readiness

- The default ruleset and its real `nft --check`/kernel behavior still require a
  Linux environment. Simulated command execution is not proof of enforcement.
- Provider-specific public management IPs require provider policy input.
- Global forwarding restoration uses a locked SENTRY registry, but a non-SENTRY
  process changing forwarding concurrently is outside TEN's ownership model.
- Real DHCP/DNS interoperability across the ten-OS matrix is unverified.
- SENTRY is **not ready to be called production-verified** until the gated real
  Linux/VM isolation and performance tests pass on each target provider.
