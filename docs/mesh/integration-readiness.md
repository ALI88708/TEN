# MESH Integration Readiness

## Non-negotiable boundaries

- **AuthProxy** remains the production Controller↔Runtime path and is unchanged.
- **API Key Manager** remains TEN's identity/rotation system; its key never
  encrypts MESH traffic.
- **SENTRY** remains the guest isolation boundary. MESH cannot grant guest access
  to the host, Controller, management interfaces or provider infrastructure.
- **QEMU/VNC/Terminal/QCOW2/Snapshots** are not switched to MESH in this phase.

## Proposed optional adapter

1. Keep AuthProxy as the default and introduce an explicit, opt-in adapter only.
2. Authenticate MESH endpoints through the existing API-key-authenticated
   provisioning channel; exchange only public node descriptors, never API keys.
3. Bridge the adapter to AuthProxy using bounded message framing, not raw guest
   traffic and not a second management plane.
4. Map interactive VNC/terminal to interactive routing and QCOW2 to bulk routing.
5. Preserve signed request/replay checks and existing cookie/Origin policy at
   the application layer; MESH transport is additive, not an authentication bypass.
6. Require explicit failure and migration status in Controller, with no direct
   downgrade at strict privacy levels and no SENTRY changes.

## Required before any opt-in rollout

- Independent protocol review and distributed revocation/anti-rollback.
- Real independent relay hosts and production key custody.
- VNC/terminal/QCOW2 interoperability and large-file tests.
- Route ownership under concurrent sessions, DoS tests, and real NAT/provider
  compatibility checks.
- Reproducible performance comparison and failure/cancellation validation.

## Current status

No production adapter or default path change was implemented. This phase adds
local/multi-process validation, security hardening, a repeatable independent-host
harness, and a local benchmark only. It does not establish production readiness.
