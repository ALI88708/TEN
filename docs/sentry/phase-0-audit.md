# TEN SENTRY — Phase 0 Audit (2026-12-13)

## Current state

- QEMU networking is explicit in `tek_runtime/qemu.py`: `restricted` maps to
  `-nic user,model=virtio,restrict=on`, `user` maps to unrestricted slirp, and
  `none` disables networking. There is no TAP, bridge, hostfwd or guestfwd.
- `restrict=on` is the current isolation boundary and also prevents normal
  Internet egress. It must remain the failure fallback, not be removed to make
  networking appear to work.
- `tuning.py` appends `ipv6=off` to slirp networking. A TAP backend must not get
  that slirp-specific suffix; SENTRY has to enforce IPv6 at its own interface
  and firewall.
- Controller provisioning currently hardcodes `network=restricted`; the runtime
  provisioning whitelist accepts only `restricted` or `none`.
- The management plane is separate already: QEMU VNC/QMP are loopback,
  websockify bridges VNC, and Controller traffic uses the authenticated
  AuthProxy + Cloudflare/relay transport. Guest traffic does not need that
  tunnel.
- Existing capability discovery reports root/tools/KVM and namespace/cgroup/
  seccomp observations. It does not probe CAP_NET_ADMIN, nftables, TAP or DHCP/
  DNS tooling, so SENTRY needs an extension of that model, not a provider-name
  special case.
- The runtime stops QEMU, display, tunnel and proxy explicitly. SENTRY must hook
  into that lifecycle and clean only resources it owns.

## Main risks

1. Simply changing slirp to `restrict=off` would expose host services through
   QEMU's user-mode stack; host netfilter cannot reliably enforce that internal
   path. This is not an acceptable SENTRY design.
2. A TAP device without an INPUT policy would expose host services even if
   forwarded traffic were filtered. Both INPUT and FORWARD hooks are required.
3. DHCP/DNS must be offered without opening other host services. A per-VM
   dnsmasq bound only to the guest TAP is the smallest normal-Internet design.
4. Provider DNS can be private. DNS may be answered by the gateway, but a
   rebinding result must still be blocked when the guest connects to the
   protected address. DNS itself is not the isolation mechanism.
5. Enabling IPv4 forwarding is a global host setting. Cleanup must not disable
   forwarding that belonged to another service or another active SENTRY VM.
6. nftables/dnsmasq/TAP can be missing or unusable even as root. CAP_NET_ADMIN
   and real resource creation, not root alone, determine full support.

## Chosen architecture

Per-VM unbridged TAP + per-VM /30 + per-VM nftables table + NAT + per-VM
dnsmasq bound to that TAP. Full secure egress requires CAP_NET_ADMIN, ip/nft/
dnsmasq and /dev/net/tun. Any failure falls back to `restrict=on` (isolated), not
unrestricted slirp and not an unprotected TAP. IPv6 is disabled only on the
SENTRY TAP and dropped by the guest chains; host IPv6 is untouched.

No Linux environment is available on this Windows development machine (the
installed WSL distribution has no usable WSL2 kernel). Real nftables/VM/provider
and performance tests therefore remain explicitly Not Executed; unit and
simulated integration tests are not presented as proof of real Linux isolation.
