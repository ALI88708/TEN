# Provider Compatibility

MESH has no provider SDK dependency and no Kaggle/ModelScope special case. Node
registration is based on reachable host/port, signed identity, declared
capabilities, explicit trust, and observed health.

## Connectivity model

The local prototype uses outbound TCP, so relays and the Runtime do not need
inbound guest networking or a public VM interface. Real deployment still needs
reachable relay listeners, which can run on user-owned or separately managed
nodes. NAT traversal, public relay discovery, and provider firewall compatibility
remain deployment tasks, not assumptions.

Cloudflare and the existing FRP relay remain the production TEN transport for
now. MESH does not replace them or route Guest Internet through the Controller.
SENTRY remains the only guest-network isolation enforcement layer.

## Capability truth table

| Capability | Current prototype behavior |
|---|---|
| Loopback TCP | Implemented and tested |
| Outbound TCP to registered nodes | Designed, not real-provider tested |
| UDP/QUIC | Not implemented; no fallback claim |
| Public relay discovery | Manual directory registration only |
| Provider secret manager | Not required by the prototype |
| NAT traversal/relay hosting | Not verified |
| Tor transport | Not implemented and not required |
| IPv6 transport | Not implemented; this is separate from SENTRY guest IPv6 blocking |

A production adapter must report unsupported/degraded states rather than
silently falling back to direct or an unauthenticated transport.
