# MESH Threat Model

## Visibility in the prototype

| Actor | What it can know | What it should not learn |
|---|---|---|
| Controller | Full route, all identities, plaintext | — |
| Entry relay | Controller connection and next relay | Runtime identity/route tail and E2E plaintext |
| Middle relay | Previous and next relay | Controller address, Runtime identity, E2E plaintext |
| Exit relay | Previous relay and Runtime endpoint | Controller address and E2E plaintext |
| Runtime | Endpoint identity and plaintext | Complete route or Controller network address beyond its peer |
| Provider/network observer | IPs, timing, sizes, availability | E2E plaintext and valid signatures/keys |
| Directory | Registered descriptors and health metadata | Plaintext sessions or private keys |

Sealed extensions hide route-tail commands from earlier relays. E2E encryption
hides application content from every relay. Per-hop encryption protects each
network link. These are architectural goals of the prototype, not independently
verified anonymity properties.

## Attacks considered

- Malicious descriptor/signature: rejected.
- Pinned endpoint substitution: `WRONG_NODE` or authentication failure.
- Revoked client/relay: rejected by directory checks.
- Sealed extension tampering: AEAD/signature failure.
- Replay/out-of-order frames: strict per-direction sequence rejection.
- Ciphertext modification: ChaCha20-Poly1305 tag failure.
- Oversized/malformed frames: bounded reads and explicit errors.
- Direct downgrade at private/maximum levels: `NO_SECURE_ROUTE`.
- Self-declared trust/provider independence: ignored; Maximum requires operator
  trust and at least two attested providers.
- Cross-connection route access: per-connection route ownership is enforced.
- Duplicate endpoint identities and replayed hellos/extensions are rejected.
- Resource exhaustion: handshake, route, session and log bounds apply.
- Relay failure: close the route; migration establishes a fresh authenticated
  session before closing the previous one.

## What MESH cannot hide

- That a user communicates with a provider or relay.
- Timing, packet sizes, route churn, and traffic volume.
- Colluding relays correlating those observations.
- A malicious directory manipulating discovery or availability metadata.
- Sybil deployments created by an attacker with many identities/providers.
- Compromised Controller or Runtime endpoints and their plaintext.
- Revocation updates not yet propagated to independently running relay
  processes; local revocation is not a distributed revocation protocol.
- Provider-specific metadata not supplied as a protected CIDR.

No claim of Tor-level anonymity, global passive-adversary resistance, or
provable unlinkability is made. A production design needs independent protocol
review and measurements against these threats.
