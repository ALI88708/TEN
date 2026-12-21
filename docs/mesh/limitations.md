# MESH Limitations and Unimplemented Features

- This is a **local prototype**, not a production TEN transport or a reviewed
  anonymity network.
- Only loopback TCP was executed. Real providers, independent servers, NAT
  traversal, relay discovery on the Internet, QUIC, Tor integration, and
  multi-server migration are not implemented or verified.
- The framing is custom despite using reviewed cryptographic primitives. It has
  not had independent cryptographic protocol review.
- Node trust and provider diversity are administrative metadata, not Sybil
  protection. Directory compromise and relay collusion remain possible.
- No anonymity, unlinkability, Tor-level privacy, or global traffic-analysis
  resistance is claimed. Timing and size information remains visible.
- There is no live AuthProxy/Controller transport switch yet. Cloudflare/FRP
  remains TEN's current path, and MESH does not carry VNC/QCOW2 in production.
- A local single-host benchmark exists (`benchmarking.md`), but no independent-
  host/provider benchmark, Tor/WireGuard comparison, or ten-OS compatibility
  test exists.
- Multi-process tests run separate OS processes on one Windows host. They are
  not independent-host or real-provider validation.
- Distributed revocation/anti-rollback is not implemented. Revocation in the
  Controller directory does not update independent relay directories.
- Production private-key custody is unspecified; the harness's unencrypted
  identity files are for testing only.
- Independence attestation and health inputs require external verification;
  self-declared provider labels are not accepted as proof.
- Key storage for production node identities, identity revocation distribution,
  directory consensus, route padding, congestion control, DoS resistance, and
  formal migration semantics need further work.
- The API Key Manager is not replaced, SENTRY is unchanged, and no guest data
  plane is opened to the host or management tunnel.

Production requires real independent relays, provider integration, end-to-end
VNC/terminal/file-transfer validation, security review, and reproducible
performance results before readiness can be claimed.
