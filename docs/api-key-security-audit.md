# API Key Manager — Security Audit and Hardening (2026-12-13)

Scope: the existing API key manager only. No second credential system, no HKDF
or `sign_request` change, no tunnel/protocol redesign, and no changes to guest
features beyond scrubbing credentials from child-process environments.

## Findings and fixes

### 1. Controller vault stored plaintext keys on Windows — fixed

`apikeys.json` previously held base64 key material, which is encoding, not
encryption. ACL alone was not sufficient. The vault now uses current-user
**Windows DPAPI** through `CryptProtectData`/`CryptUnprotectData` (Crypt32,
UI forbidden), with atomic writes. Existing plaintext entries are migrated on
load. Other platforms retain the explicit owner-only permission model.

DPAPI protects against offline copies and other Windows users, not against
malware running as the same user. Migration cannot erase old sectors, backups,
or copies that were already shared.

### 2. Reconnect after a boot renewal could save the old key — fixed

When the descriptor's `key_version` differs from the vault, the Controller now
calls signed `sync` and stores the current key. It no longer writes the supplied
previous key over the vault. Recovery remains grace-bounded and returns 401
after grace.

### 3. Duplicate concurrent rotations — fixed

Runtime rotation now coalesces concurrent callers into one completed record.
Controller rotation is single-flight. Sequential intentional rotations still
advance `key_version` normally. Atomic persist-before-activate behavior is
unchanged, so a failed store write leaves the old key active.

### 4. Long-lived connected sessions needed a renewal check — fixed

The Controller checks expiry every 15 minutes using its existing Tk event loop
and performs the same signed rotation when the 48-hour margin is reached. No
notebook thread, provider scheduler, or additional process was added.

A runtime running beyond expiry **without a Controller** intentionally does not
rotate unilaterally: there is no authenticated recipient for the new key. The
old key expires and a fresh pairing is required.

### 5. Child processes inherited legacy/managed secrets — fixed

QEMU, swtpm, websockify and cloudflared now receive an environment that omits
`TEN_SESSION_SECRET`, `TEK_SESSION_SECRET` and `TEN_API_KEY_BLOB`. Other
provider configuration is retained. No secret was added to a command line.
The managed memory fallback remains process-local rather than `os.environ`.

### 6. Verifier and output handling — verified/documented

The verifier is HMAC-SHA256 bound to `runtime_id`; it cannot practically reveal
a random 256-bit key. `verifier_matches` uses `hmac.compare_digest`. It is not
used as a standalone authenticator.

The first key reveal is intentionally shown once and is not repeated. It is,
however, notebook output: the notebook and `docs/api-keys.md` now explicitly
tell the user to clear that cell output before saving or sharing. No claim is
made that already-saved/shared output is retroactively erased.

## Test classification

### Unit and integration tests actually executed on Windows

- Key generation, runtime isolation, expiry, revocation, current/previous/grace,
  runtime restart, failed persistence, replay and concurrent rotation.
- Real Auth Proxy HTTP route: status/rotate/sync, old-key rejection after grace,
  wrong/foreign key rejection, replayed nonce rejection, legacy 501 behavior.
- Controller vault restart, host binding, per-runtime isolation, sync after a
  boot renewal, single-flight and periodic renewal logic.
- Environment scrubbing, including the QEMU launch environment.

### Real Windows security-storage tests actually executed

`tests/test_windows_security_storage.py` calls the real Windows DPAPI on this
machine. It verifies ciphertext at rest, restart decryption, plaintext-vault
migration, no plaintext temporary files, and rejection of a corrupt blob.
These are not provider or tunnel tests.

### Simulated provider tests

Adapter fakes cover a provider with a secret manager, a provider without one,
and an unwritable state directory. They prove capability selection only.

### Not executed

- No real provider secret manager (Kaggle or otherwise).
- No real Cloudflare Tunnel rotation/sync test.
- No real seven-day elapsed-time test (controlled clocks are used).
- POSIX 0600 tests are skipped on this Windows machine.
- No QEMU/VNC/snapshot/QCOW2/plugin behavior test was added for this audit;
  their existing suites were run for regressions.

## Verification totals

- ten-runtime: **470 passed, 0 failed, 40 skipped** (exit 0).
- ten-controller: **329 passed, 0 failed, 2 skipped** (exit 0).
- notebook release: **5 passed**.
- Controller smoke: window opened and event loop ran.

One runtime full-suite run had a transient `ConnectionAbortedError` in
`test_disk_endpoints.py::test_upload_requires_a_cookie`; it passed in isolation
and the following full run passed. It is not counted as a hidden failure.

## Remaining limits

- DPAPI cannot defend against malicious code already running as the same user.
- The initial notebook reveal must be manually cleared before sharing output.
- No independent runtime-only renewal exists, by design; an unattended runtime
  eventually requires fresh pairing.
- A real provider/tunnel end-to-end rotation remains **Not Verified**.
