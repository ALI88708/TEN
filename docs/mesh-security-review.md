# TEN MESH security review (2026-12-24)

**Scope:** code-level security review of the `ten_mesh` package on the
gap-assessment branch (`arena/9bd74c81-ten`), executed before any further
MESH work — step 9 of the V9.1.0 gap assessment is explicitly "MESH
separately after security review". This is a logic/security review with
tests, **not** a penetration test and **not** a third-party audit.

**Outcome:** MESH remains a **locally validated prototype** and stays
**out of the production path**. AuthProxy/Cloudflare/FRP remain the
default transport; no production traffic switches to MESH.

## 1. Evidence executed with this review

- `packages/ten-mesh` suite on Python 3.11.2: **44 passed** (includes
  crypto, phase-5 security, security+migration, routing, local-TCP and
  multi-process suites), plus the CI matrix runs recorded in
  `docs/testing-status.md` §1.
- Review surfaces read end-to-end: `crypto.py`, `identity.py`,
  `transport.py`, `relay.py`, `route.py`, `directory.py`, `routing.py`,
  `client.py` (1,266 lines total package).

## 2. Architecture and cryptographic posture (verified in code)

| Area | Finding |
| --- | --- |
| Peer handshake | Mutual: client pins the expected descriptor (`WRONG_NODE`), server enforces directory lookup + revocation + optional expected-peer pin; both sides sign the full transcript (hello-substitution bound); ±30 s freshness; 64 KiB handshake cap; handshake/idle timeouts. |
| Session crypto | Ephemeral X25519 ECDH → HKDF-SHA256 directional keys → ChaCha20-Poly1305; separate long-term Ed25519 for signatures only (no key reuse across roles); sequence-bound nonces per direction; strict in-order replay rejection; 1 MiB frame cap; 3600 s session expiry. Forward secrecy per session and per sealed extension (ephemeral keys). |
| Relay surface | Handshake concurrency bound (64), route capacity bound (128), strict route-id grammar (32 hex), per-connection route ownership enforcement, hello replay guard (60 s window), sealed-extension replay guard (fingerprint, 60 s), idle timeouts, fail-closed error paths. |
| Sealed route extension | Per-hop X25519 seal to the exact next node + Ed25519 signature over command+ephemeral, route-id binding, ±30 s staleness, revocation-checked sender. Intermediate relays cannot read tail commands. |
| Endpoint E2E | Session limit + expiry sweep, transcript-bound server hello, handler bytes contract, per-send revocation re-check on the session side (`_assert_route_allowed`). |
| Directory/trust | Signed descriptors; node_id bound to identity key; descriptor self-claims never authoritative — trust is operator-supplied; identity and endpoint conflict detection; revocation; `require_unrevoked` gates every connect, next-hop and extension path. |
| Routing policy | Hard privacy gates (direct routes disallowed at MAXIMUM privacy), workload validation, hysteresis/cooldown against route flapping. |
| Key custody | `save_private` is an owner-only (0600) atomic file and is explicitly documented as **test-node custody**; production requires an OS secret store. |

## 3. Findings

### F1 (fixed in this review): endpoint E2E handshake skipped the trust gate

`MeshApplication.__call__` looked clients up with `directory.descriptor()`,
which returns any registered descriptor. A node **revoked after opening its
relay connection** — or registered as **untrusted** — could still complete a
*new* endpoint E2E handshake, because revocation/trust were only checked at
connection time and on the session side. Every other lookup path already
used `require_unrevoked` (transport accept, relay next-hop, sealed
extension sender, session route checks).

- **Fix:** `route.py` now calls `directory.require_unrevoked(client_id)`
  before verifying the client hello.
- **Regression test:** `test_e2e_handshake_refuses_revoked_or_untrusted_client`
  in `tests/test_phase5_security.py` (revoked → `UNAUTHORIZED_NODE`,
  untrusted → `UNAUTHORIZED_NODE`, trusted baseline still establishes).
- Suite after fix: **44 passed**.

### Residual risks (documented, not defects)

1. **Directory is in-memory and operator-fed** — no distribution,
   persistence, or Sybil resistance; the package docstring states a
   directory is "discovery, not proof of honesty". Any deployment needs a
   defined registration/attestation process first.
2. **Metadata visibility** — relays see route ids, frame sizes, timing and
   topology (payloads are E2E-encrypted; sealed extensions hide tail
   commands). Privacy levels change relay counts but MESH is not an
   onion-anonymity system.
3. **Trusted-peer assumption** — every connection is an authenticated,
   directory-trusted node; a compromised trusted node can use routes it is
   entitled to (ownership checks limit cross-route access, not malice by an
   owner).
4. **Time sync** — ±30 s handshake/staleness windows assume reasonable
   clock sync (NTP) on participants.
5. **No external audit / penetration test** — this review is one
   engineering pass, consistent with the V9 audit report's own caveat.
6. **Key custody** — plaintext key files remain in the test helper only.

## 4. Promotion gates (all currently CLOSED)

| Gate | Status |
| --- | --- |
| Security review of `ten_mesh` code | **Done (this document)** — one fix landed with regression test |
| OS key custody instead of test key files | Not started |
| Directory distribution/persistence + Sybil policy | Not started |
| Metadata-traffic analysis evaluation | Not started |
| Independent security audit / pentest | Not started |
| Interop tests against real deployments | Not started |
| Production transport decision | **MESH stays off**; AuthProxy/Cloudflare/FRP remain default |
| Physical-host multi-node verification | Not started (local multi-process/TCP only) |

Until every gate above passes, MESH must not carry production traffic and
must not be described as production-ready — consistent with
`docs/release-readiness-v11.md` and the V9 final report ("do not promote
MESH automatically").
