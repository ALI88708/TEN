# TEN MESH

Adaptive private routing for TEN, implemented first as an isolated prototype in
`packages/ten-mesh`. It does **not** replace TEN's current Cloudflare/relay
transport, API Key Manager, AuthProxy, or SENTRY.

## Status

- Direct and 2/3-relay routes run over **real loopback TCP** in local tests.
- Adaptive routing supports `performance`, `balanced`, `private`, and `maximum`.
- Signed node identities, revocation, per-hop encryption, sealed route extension,
  end-to-end application encryption, replay rejection, and secure migration are
  implemented in the prototype.
- Phase 5 adds operator-verified trust, independence attestation, route
  ownership, bounded resources, replay/duplicate protection, route hysteresis,
  structured diagnostics, real multi-process tests, and a local benchmark.
- No production transport switch, real provider, multi-server deployment, Tor or
  QUIC integration, anonymity guarantee, or performance claim is made.

## Documents

- [Architecture](architecture.md)
- [Threat model](threat-model.md)
- [Routing design](routing-design.md)
- [Cryptographic design](cryptographic-design.md)
- [Provider compatibility](provider-compatibility.md)
- [Performance design](performance-design.md)
- [Limitations](limitations.md)
- [Implementation report](implementation-report.md)
- [Security audit](security-audit.md)
- [Cryptographic review](cryptographic-review.md)
- [Benchmarking](benchmarking.md)
- [Integration readiness](integration-readiness.md)

## Privacy model

| Level | Direct allowed | Relay requirement |
|---|---|---|
| Performance | Yes, when healthy | One-hop fallback if direct is unhealthy |
| Balanced | Yes, when policy thresholds pass | Two relays otherwise |
| Private | **No** | Two relays required |
| Maximum | **No** | Three verified relays, at least two attested providers |

Privacy is a hard gate. If no route satisfies it, selection fails with
`NO_SECURE_ROUTE`; there is no direct downgrade.
