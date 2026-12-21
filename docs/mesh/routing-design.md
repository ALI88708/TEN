# Adaptive Routing Design

## Gates before scoring

1. Endpoint must be registered and unrevoked.
2. Direct routes exist only at `performance` and `balanced`.
3. `private` requires two available, trusted relays; `maximum` requires three
   verified relays from at least two providers.
4. Relays with load ≥ 0.95, packet loss ≥ 0.25, revocation, or unavailability are
   excluded.
5. Balanced direct is used only when RTT ≤ 300 ms and loss ≤ 0.05. Performance
   still rejects a dead/congested direct path.
6. If nothing satisfies the policy, selection fails closed. Faster direct
   connectivity is never used to bypass privacy.

Trust metadata is not treated as a security score. `verified` is an explicit
administrative input; health metrics describe current conditions only.

## Deterministic scoring

Candidates are permutations of the best eligible relays (bounded for CPU).
Scores are averages over the route:

- Interactive: `RTT + 2*jitter + 1000*loss + 200*load + 300*instability`.
- Bulk: `-throughput + 0.2*RTT + 2000*loss + 200*load + 300*instability`.
- Control: `RTT + 2000*loss + 300*load + 500*instability`.

Lowest score wins. The reason field records privacy/workload selection, making
choices testable rather than an opaque trust score. Workload-specific policy is
allowed because VNC/terminal traffic and QCOW2 transfers have different needs.

## Failure and migration

A failed route is not silently changed to another privacy class. Migration uses
an explicit replacement route, opens and authenticates its new E2E session, and
only then closes the old one. New ephemeral keys and replay sequences are used.
