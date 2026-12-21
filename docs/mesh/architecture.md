# MESH Architecture

## Phase 0 audit

Current TEN connectivity is Controller → HTTPS/AuthProxy → Runtime, carried by
Cloudflare Quick Tunnel or the user-owned FRP relay. Authentication derives from
the existing API key/session secret, with signed requests, cookies, replay-
protected nonces, and key rotation. Guest networking is separately protected by
SENTRY (per-VM TAP/nftables/NAT/dnsmasq). MESH does not change any of these.

Integration boundaries:

- API Key Manager remains the TEN identity root; it never becomes a MESH data
  encryption key.
- AuthProxy remains the current management plane and the default transport.
- MESH relay/application framing is a separate prototype data plane, not a new
  AuthProxy endpoint and not a second TEN account system.
- SENTRY and QEMU networking are untouched; MESH cannot open guest-to-host
  access or bypass its fail-closed behavior.

## Prototype components

- `identity.py`: Ed25519 identity and signed X25519 encryption descriptors.
- `directory.py`: descriptor verification, operator-supplied trust and
  independence attestation, endpoint conflict detection, health, revocation.
- `routing.py`: deterministic workload/privacy-aware route selection.
- `crypto.py`: directional AEAD channels and sealed route-extension commands.
- `transport.py`: authenticated handshake, bounded framed TCP transport.
- `relay.py`: local relay listener, next-hop forwarding, route cleanup.
- `route.py`: route construction and endpoint E2E application sessions.
- `client.py`: adaptive connection and establish-then-close migration.
- `metrics.py`: local RTT/jitter/loss/throughput observations.
- `events.py`: bounded structured diagnostics without payload/secret text.

Relay routes have per-connection owners. Handshakes, routes, sessions and event
logs are bounded; handshakes and extension commands have replay caches. Route
migration supports hysteresis/cooldown to prevent metric-driven flapping.

## Route construction

For Controller → A → B → Runtime:

1. Controller opens an authenticated channel to A and asks A to connect to B.
2. Controller sends an extension sealed for B; A only forwards it. B opens the
   next hop to Runtime.
3. A third relay adds another sealed extension in the same way.
4. Controller and Runtime perform an E2E handshake through data frames.
5. Application payloads are E2E encrypted; each link additionally has its own
   authenticated encryption.

A relay knows its immediate neighbors. It does not need the complete route or
plaintext application data. The directory is used to pin every next identity,
preventing substitution of an unregistered next node.
