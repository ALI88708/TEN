# MESH Cryptographic Review

## Verified in code and tests

- **Mutual authentication:** Ed25519 signatures over node descriptors and hello
  transcripts; peers are checked against pinned identities. Server signatures
  cover the complete client/server transcript.
- **Forward secrecy model:** fresh X25519 ephemeral exchanges per link, E2E
  session and sealed extend. Static identity compromise should not reveal old
  ephemeral sessions. This is a design property, not a formal proof.
- **Key separation:** transcript-derived HKDF-SHA256 keys use distinct labels for
  client→server, server→client and sealed extension traffic. TEN API keys are
  never traffic keys.
- **Directional nonces:** each direction has an independent key and a strictly
  increasing 64-bit sequence; nonce = four zero bytes + sequence. Sequence is
  authenticated as associated data.
- **Replay/order:** receivers accept only the next sequence once. Replayed
  handshakes and route extensions are rejected by digest caches; extension
  route IDs are authenticated inside the sealed payload.
- **Integrity:** ChaCha20-Poly1305 rejects modified ciphertext and wrong keys.
- **Bounds/expiry:** 1 MiB frames, 64 KiB handshakes, 30-second hello/extend
  freshness, one-hour default channel TTL, and explicit session cancellation.
- **Reconnection/migration:** fresh ephemeral keys and new sequence state; new
  route is established before the old one closes.
- **Downgrade:** private and maximum reject direct routes and return
  `NO_SECURE_ROUTE` when gates cannot be satisfied.

## Not proven

- No formal security proof or independent cryptographic protocol review.
- No guarantee against global traffic analysis, collusion, Sybil deployments,
  directory compromise or endpoint compromise.
- No distributed revocation/anti-rollback protocol across independent hosts.
- No production identity-key custody/rotation system.
- No proof that custom framing interoperates with TLS 1.3, QUIC or WireGuard.
- Direct TLS in the benchmark is a self-signed transport reference, not an
  identity-equivalent comparison.

## Verdict

Primitive selection and local behavior are appropriate for a prototype. The
protocol is **not** a reviewed anonymity system or a production-proven transport.
