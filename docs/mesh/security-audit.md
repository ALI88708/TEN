# TEN MESH Phase 5 Security Audit

Source review and executed local/multi-process tests. No independent external
reviewer result was obtained (the review service failed), so this document does
not claim an independent security certification.

## Fixed findings

### MESH-01 — Critical: self-declared `verified` trust satisfied Maximum
- **Files:** `directory.py`, `routing.py`.
- **Reproduce:** a node signs a descriptor with `trust=verified` and is accepted
  into Maximum without any operator verification.
- **Impact:** arbitrary relays could satisfy the strongest routing policy.
- **Fix:** operator-supplied `trust=unknown|standard|verified` is authoritative;
  descriptor trust text is not.
- **Test:** `test_self_declared_verified_is_not_operator_verified_trust`.

### MESH-02 — Critical: provider labels were treated as independence
- **Files:** `directory.py`, `routing.py`.
- **Reproduce:** three relays list different providers with no attestation.
- **Impact:** false infrastructure-diversity assurance.
- **Fix:** Maximum requires at least two attested providers. Unattested diversity
  fails closed with `NO_SECURE_ROUTE`.
- **Test:** `test_maximum_requires_independence_attestation_not_provider_labels`.

### MESH-03 — High: no per-connection route ownership
- **Files:** `relay.py`.
- **Reproduce:** another authenticated connection could reference an existing
  route id and forward or close it.
- **Impact:** cross-session route hijack/denial of service.
- **Fix:** owner is bound at route creation and checked for data/extend/close;
  missing routes are allowed only for initial sealed extension or direct app.
- **Test:** `test_route_owner_is_required_for_data_extend_and_close`, plus all
  direct and multi-hop regressions.

### MESH-04 — High: unbounded routes, sessions and handshakes
- **Files:** `relay.py`, `route.py`.
- **Reproduce:** repeated route/session/handshake creation exhausts threads and
  memory.
- **Impact:** resource exhaustion/DoS.
- **Fix:** bounded handshakes, route/session caps, stale session purge, and
  handshake/idle timeouts.
- **Test:** `test_application_session_capacity_is_bounded`, malformed handshake
  and concurrent-session tests.

### MESH-05 — High: handshakes could be replayed
- **Files:** `relay.py`, `transport.py`.
- **Reproduce:** resend an identical signed client hello.
- **Impact:** unnecessary sessions and CPU/memory pressure.
- **Fix:** a 60-second per-relay digest cache rejects `REPLAYED_HANDSHAKE`.
- **Test:** `test_handshake_replay_guard_rejects_duplicate_nonces`.

### MESH-06 — Medium: duplicate host/port identities
- **Files:** `directory.py`.
- **Reproduce:** two different identities register the same nonzero endpoint.
- **Impact:** endpoint impersonation and route ambiguity.
- **Fix:** `ENDPOINT_CONFLICT` on registration.
- **Test:** `test_duplicate_endpoint_identity_is_a_registration_conflict`.

### MESH-07 — Medium: noisy metrics cause route flapping
- **Files:** `routing.py`, `client.py`.
- **Reproduce:** tiny score improvements repeatedly migrate sessions.
- **Impact:** instability and unnecessary key/handshake work.
- **Fix:** 20% minimum improvement plus 60-second cooldown; failed routes may
  bypass cooldown. New route opens before old route closes.
- **Test:** `test_route_stabilizer_rejects_margin_and_cooldown_flapping`.

### MESH-08 — Medium: raw socket failures and idle handshakes
- **Files:** `transport.py`, `route.py`, `relay.py`.
- **Reproduce:** dropped peer or an idle unauthenticated socket.
- **Impact:** inconsistent errors and hung handler threads.
- **Fix:** bounded handshake/idle timeouts and structured `CONNECTION_FAILED`.
- **Test:** relay failure and `status()`/cancellation paths.

## Remaining findings — not fixed

### MESH-09 — High: revocation is not distributed to other processes
- **Reproduce:** revoke in the controller directory while a relay runs in a
  separate process. The controller stops its next send, but the remote relay's
  directory does not learn that revocation.
- **Impact:** production revocation propagation is incomplete.
- **Required work:** authenticated revocation updates with version/expiry and
  anti-rollback behavior across independent nodes.
- **Status:** NOT FIXED. Local revocation works; distributed propagation is not
  claimed.

### MESH-10 — High: production private-key custody is unspecified
- **Reproduce:** `NodeIdentity.save_private` writes unencrypted local test keys.
- **Impact:** unsuitable production key storage if copied to a real host.
- **Required work:** provider/OS secret store and rotation/custody policy.
- **Status:** only the repeatable test harness is implemented.

### MESH-11 — Medium: availability and attestation inputs are not independently proven
- **Impact:** health and independence still depend on operator/provider inputs.
- **Required work:** independent probing and signed attestation verification.
- **Status:** explicitly reported, not presented as proof.

### MESH-12 — Medium: traffic analysis remains possible
- **Impact:** timing, sizes, churn and colluding relays can correlate activity.
- **Required work:** padding/cover policy and measurement; no anonymity claim.
- **Status:** NOT FIXED.

### MESH-13 — Medium: no formal protocol proof or independent cryptographic audit
- **Impact:** custom framing may have issues beyond primitive correctness.
- **Required work:** independent protocol review and production transport
  interoperability testing.
- **Status:** NOT CLAIMED.
