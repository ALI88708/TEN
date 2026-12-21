# TEN — Protocol (ten/9)

**Status:** V9 implemented baseline
**Scope:** `ten/9` descriptor, pairing, authenticated viewer/status/control routes;
v1 relay control envelopes remain a draft.

---

## 1. Versioning

| Layer | Identifier | Status |
|---|---|---|
| Session descriptor | `ten/9` | Implemented in M1 |
| Control channel | `tek/1` | Draft only |
| Package versions | SemVer (`0.1.0`) | — |

Rules:

- A major protocol mismatch is rejected with `VERSION_MISMATCH`.
- Minor versions add optional fields; unknown fields are ignored.
- The descriptor's `protocol` field is authoritative for the session.

## 2. Roles and trust

- **Runtime** holds the VM, the session secret, the tunnel, and the disk.
- **Controller** holds the same secret, verifies the pairing nonce and fingerprint, and
  drives the viewer.
- **Relay** (v1) is a signaling rendezvous. It never receives the secret, the VNC
  password, or pixels.

The tunnel hostname is unauthenticated to anyone who learns it. It is not a credential.
The secret is the credential.

## 3. Session secret

- 32 random bytes from the OS CSPRNG (`secrets.token_bytes(32)`), generated once per
  session and never reused across sessions.
- Encoding: base64url without padding (43 characters).
- Never printed, never placed in a URL, never written to a log or a status file.
- Stored in memory by both sides; the controller may persist it only in the OS keychain
  for the lifetime of the session.

Derivations:

```
secret = secrets.token_bytes(32)     # per-session CSPRNG output, never reused

# Short-lived display credential.
auth_token(w) = base64url(HKDF-SHA256(
    ikm  = secret,
    salt = b"tek/v0",
    info = b"tek/v0/auth/" + ascii(w),   # w = floor(unix_time / 300)
    L    = 32
))                                   # 43 characters

# One-shot descriptor fetch credential.
descriptor_token = base64url(HKDF-SHA256(secret, b"tek/v0", b"tek/v0/descriptor", L=32))

# Second factor for the RFB handshake, behind the auth proxy.
vnc_password = base64url(HKDF-SHA256(secret, b"tek/v0", b"tek/v0/vnc", L=6))   # 8 chars

# Human-comparable session fingerprint.
fingerprint = SHA256(secret)[0:4].hex()   # 8 hex characters

# Human-visible check that the runtime holds the same secret.
pairing_nonce = base64url(HKDF-SHA256(secret, b"tek/v0", b"tek/v0/pair", L=4))[:6]
```

Rotation and acceptance, precisely:

- `w` is an ASCII decimal integer, no padding, no sign.
- The proxy accepts `w-1`, `w`, and `w+1` measured against the server clock: ±5 minutes
  of skew in either direction.
- A token minted at the end of window `w` dies when `w+1` closes (~5 min). One minted at
  the start of `w` dies at the end of `w+1` (~15 min). The bound is 5–15 minutes.
- No token outlives the session. `ended`, `failed`, or `lost` invalidates every derived
  credential immediately, independent of the window.
- `info` strings are ASCII and domain-separated by purpose; no two purposes share one.
- The pairing nonce is displayed but is **not** accepted by any endpoint. It is a human
  check only, never authentication.

The 8-character VNC password is a VNC protocol constraint and a second layer only; it is
never the authentication boundary (`docs/architecture.md` §10.1).

## 4. Session descriptor (`ten/9`)

The descriptor is **session data, not public output**. It contains no secret and no
password, but it is still treated as sensitive: it is written with mode `0600` and served
only over an authenticated endpoint.

Transport:

- `GET /tek/descriptor` with `Authorization: Bearer <descriptor_token>`.
- `401 AUTH_REQUIRED` without a valid token; `401 AUTH_EXPIRED` outside the window.
- The runtime never writes the descriptor to stdout, stderr, or a world-readable file.
- The notebook displays only the tunnel hostname and a 6-character pairing nonce.

Descriptor body:

```json
{
  "schema": "ten.session.v9",
  "protocol": "ten/9",
  "session_id": "s_01J9Z6K3W7",
  "created_at": "2026-10-30T10:00:00Z",
  "expires_at": "2026-10-30T22:00:00Z",
  "runtime_version": "9.0.0",
  "secret_fingerprint": "9f2c1a7b",
  "display": {
    "transport": "vnc",
    "url": "https://example-words.trycloudflare.com/tek/viewer",
    "password_scheme": "hkdf-sha256/v1",
    "geometry": [1280, 800]
  },
  "resources": {
    "vcpu": 3,
    "ram_mb": 24576,
    "disk_gb": 17.5,
    "guest_disk_gb": 16
  },
  "guest": {
    "os": "alpine",
    "state": "booting"
  },
  "environment": {
    "schema": "ten.capabilities.v1",
    "provider": {"id": "example", "name": "Example provider"},
    "execution_method": "manual-notebook",
    "resources": {"cpu": 4, "ram_bytes": 34359738368, "disk_free_bytes": 20000000000},
    "features": {"kvm": "unavailable", "tcg": "available"},
    "details": {"virtualization": {"mode": "tcg"}},
    "limitations": ["KVM is unavailable; TCG can be used when QEMU is available."]
  }
}
```

Field rules:

- `session_id` is random and carries no authority; it is not a credential.
- `display.url` carries no token or password. It grants nothing without the auth token.
- `secret_fingerprint` lets the controller confirm it holds the right secret.
- `resources` reports the granted plan, not the requested one. `disk_gb` is safe
  scratch capacity; optional `guest_disk_gb` is the actual guest allocation.
  While `guest.state` is `awaiting_config` no VM exists and therefore no plan
  has been granted: the runtime publishes an empty `resources` object, and the
  Controller must accept it and show the allocation as pending. Values that are
  present (even in that state) must still be valid.
- `environment` is optional `ten.capabilities.v1` data. Old descriptors without it
  remain valid. Capability values can be partial or unknown and contain no secret.
- `guest.state` is one of `awaiting_config`, `provisioning`, `booting`, `ready`,
  `stopped`, `failed`. Runtime/VNC readiness does not by itself prove that the
  guest OS has finished booting, and `awaiting_config` means no VM exists yet
  (see section 6B).
- `expires_at` is provisional until measurement C9 establishes the real session limit.

The descriptor is fetched once by the controller. A controller that loses it re-fetches
it with the same derived token; the runtime never re-displays it in the notebook.

## 5. Pairing (v0)

### 5.1 Provider launch mechanisms

1. The controller generates `secret` and derives `fingerprint`, `descriptor_token`,
   `auth_token`, and `pairing_nonce`.
2. For a manual-notebook adapter, the user supplies that secret as
   `TEN_SESSION_SECRET` (or legacy `TEK_SESSION_SECRET`) and runs the runtime cell.
   TEN does not claim a notebook
   creation API. For an SSH adapter, the system `ssh` client executes a quoted
   command through TUEL; no SSH server or key is assumed to exist.
3. The runtime reads the secret, starts QEMU, the auth proxy, and the selected
   tunnel, then displays only `host=<tunnel hostname> pair=<nonce>`. No path,
   query string, token, password, or full descriptor is printed.
4. The controller verifies that `pair` matches its derived nonce, then fetches
   `https://<host>/tek/descriptor` with `Authorization: Bearer <descriptor_token>`.
   Loopback relay development may use `http://127.0.0.1` or `http://localhost`.
5. It validates `protocol`, expiry, and `secret_fingerprint`, then opens the viewer
   through the single-use kickoff flow in section 7.

### 5.2 Manual secret handling

1. The controller shows the secret once in its own UI, with a copy button. It is not a
   URL and is not written to disk by TEN.
2. The user supplies it through the provider's actual secret/environment mechanism.
3. Descriptor validation and Window VNC then follow section 5.1 steps 4–5.

### 5.3 Rejection rules

- `pair` nonce mismatch → abort with `AUTH_FAILED`; the hostname does not belong to this
  session.
- `401` on the descriptor endpoint → `AUTH_FAILED`; retry at most once, then stop.
- Fingerprint mismatch → abort with `AUTH_FAILED`, do not connect.
- Missing secret → the runtime refuses to start; it never generates and prints one.
- Descriptor expired → abort with `AUTH_EXPIRED`.
- Session in `ended`, `failed`, or `lost` → `SESSION_ENDED`. Every derived credential is
  invalid immediately; the proxy clears the cookie, closes listeners, and closes open
  WebSockets.

## 6. Control channel (`tek/1`, draft — not implemented in v0)

The v1 channel is a WebSocket between the controller and a relay, and between the
runtime and the same relay. Both sides dial out; the notebook host never accepts inbound
connections. The relay pairs them by `session_id` and a one-time code.

Envelope:

```json
{
  "v": "tek/1",
  "type": "hello",
  "id": "msg_01J9Z7...",
  "ts": "2026-10-30T10:00:05Z",
  "payload": {}
}
```

Message types:

| Type | Direction | Payload |
|---|---|---|
| `hello` | both | `role`, `session_id`, `fingerprint`, `runtime_version` |
| `welcome` | runtime → controller | `runtime_version`, `capabilities[]`, `limits{}` |
| `plan` | runtime → controller | `vcpu`, `ram_mb`, `disk_gb`, `headroom`, `reasons[]` |
| `status` | runtime → controller | `state`, `guest_state`, `awaiting_provision`, `uptime_s`, `tuning`, `gpu`, `display_ready`, `viewers` |
| `heartbeat` | both | `seq` |
| `stop` | controller → runtime | `reason`, `export` (bool) |
| `export_progress` | runtime → controller | `phase`, `bytes_done`, `bytes_total` |
| `bye` | both | `reason` |
| `error` | both | `code`, `message`, `retryable` |

Heartbeat: every 15 s; three missed heartbeats move the peer to `degraded`.

The relay forwards messages; it does not parse payloads beyond routing fields. It does
not hold the secret. Media never goes through the relay in v1; the viewer connects to
the display transport directly.

## 6A. Runtime status and VM controls (V9)

These are HTTP routes on the existing Auth Proxy, not the draft v1 relay channel.
All require `tek_session` and a valid Origin. `GET /tek/status` returns current
Runtime state, guest state, virtualization, storage, environment, and the current
operation. `GET /tek/control` returns the current operation without claiming a
new action.

`POST /tek/control` requires `Content-Type: application/json` and one of:

```json
{"action": "reset"}
{"action": "shutdown"}
{"action": "export"}
```

Only one operation runs at a time. A valid request returns `202` with an
`operation_id` and `status: accepted`; it is not completion. The Controller polls
`/tek/control` for `running`, `completed`, or `failed` with structured details.
`reset` requires a running VM. `shutdown` is an expected stop, not watchdog
failure. `export` requires a stopped VM and writes QCOW2 beneath a server-side
export directory; the Controller cannot supply an arbitrary remote path.

Expired sessions return `410 SESSION_ENDED`; invalid cookies return `401`, bad
origins `403`, unavailable operations `501`, unknown actions `400`, and conflicts
such as an active VM export or concurrent operation `409`.

## 6B. Controller-driven guest provisioning (`await_guest`)

With `main(await_guest=True)` the runtime starts **only** the control plane
(dependencies, Auth Proxy, tunnel). It publishes a descriptor whose
`guest.state` is `awaiting_config`, prints `host`/`pair`, and waits up to
`provision_timeout_s` (default 1800 s). No ISO is downloaded and no QEMU process
exists until the Controller chooses an OS. `guest.state` may therefore also be
`provisioning` (accepted, not yet booting) in `/tek/status`.

`POST /tek/provision` requires the `tek_session` cookie, a valid Origin,
`Content-Type: application/json`, a body of at most 16 KiB, and three signature
headers:

```
X-TEN-Timestamp: <unix seconds, ±300 s>
X-TEN-Nonce:     <8–64 chars of [A-Za-z0-9_-], single use>
X-TEN-Signature: hex HMAC-SHA256(HKDF(secret, "tek/v0/provision"),
                                 "<ts>.<nonce>." + body)
```

The body is canonical JSON (sorted keys, no whitespace). The payload is a strict
whitelist: `iso_url` **or** `alpine`, plus `name`, `sha256`, `disk_gb`, `ram_mb`,
`vcpu`, `firmware`, `machine`, `boot_order`, `gpu`, `tuning`, `network`, `tpm`,
`secure_boot`. Any other field is rejected with `UNKNOWN_FIELD`; raw QEMU
arguments, host paths and host PCI device IDs can never be supplied remotely.
`network` is limited to `restricted` (isolated) or `none`; guest internet is a
local notebook decision, not a remote one. HTTPS is required for `iso_url`
unless a `sha256` pins the image, and URLs with embedded credentials are
rejected.

Provisioning is accepted **exactly once**. Success returns `202` with
`{"state": "provisioning", "guest": "<name>"}` — acceptance, never guest
readiness. Errors: `401 AUTH_FAILED` (bad/expired signature), `409 REPLAYED`
(nonce reuse), `409 ALREADY_PROVISIONED`, `501 PROVISION_UNAVAILABLE`
(runtime was not started with `await_guest`), `400 UNKNOWN_FIELD` /
`BAD_VALUE` / `ISO_REQUIRED` / `INSECURE_URL`, `429 RATE_LIMITED`.

An unsatisfiable resource plan is rejected with `400 DISK_EXCEEDED`,
`RAM_EXCEEDED`, `GUEST_DISK_TOO_SMALL`, `GUEST_RAM_TOO_SMALL` or `BAD_GUEST`
**before** the single-use slot is consumed. The runtime stays in
`awaiting_config`, so the Controller can lower the values and retry on the
same session; a rejected plan never crashes the notebook cell. The Controller
mirrors the disk rule (`80 %` of `environment.resources.disk_free_bytes`) and
shows the host maximum in the guest dialog.

The Controller then polls `/tek/status` until `guest_state` is `booting` or
`ready` and `awaiting_provision` is false; only then is Open Display enabled.
`awaiting_provision` is reported by `/tek/status` while the runtime waits.

### GPU and tuning advertisement

`environment.details.security_profile` carries:

* `network_isolation`: `{mode, guest_internet, host_access, host_forwarding, ipv6}`.
* `gpu`: `{mode, blockers, gpus[], render_nodes, host_gpu_visible, resolved,
  available_modes, notes}`. `resolved` is `pending` while awaiting a guest,
  then `none`, `off`, `virgl`, `passthrough-compute` or `passthrough-display`.
  `available_modes` lists only what the host can really do, so the Controller
  never offers passthrough on a container provider.
* `qemu_profile`: `{preset, accel, cpu, disk{cache,aio,discard}, sandbox,
  guest_ipv6, gpu_mode}` — the autotune result, with every choice printed in the
  notebook log together with its reason.
* `host_device_passthrough`: true only for a real `passthrough-*` mode.

`gpu` modes: `auto`, `off`, `passthrough-compute` (physical GPU as a secondary
PCI device; the virtual adapter keeps serving VNC), `passthrough-display`
(physical GPU is the primary VGA; QEMU VNC cannot capture its framebuffer, so a
monitor or Looking Glass is required), and `virgl` (host-rendered guest OpenGL,
not CUDA). Passthrough requires Linux, IOMMU, `/dev/vfio`, root, and a GPU in an
isolated IOMMU group; the host's boot GPU is refused unless explicitly allowed.
The runtime binds the card to `vfio-pci` and restores the original host driver
on stop, on failure, and on rollback.

## 6C. QCOW2 disk upload

A local QCOW2 never becomes a remote path. It is uploaded, then referenced by a
server-issued `disk_id` in `/tek/provision` (mutually exclusive with `iso_url`
and `alpine`; a disk-only guest boots with no `-cdrom`).

* `POST /tek/disk` — signed JSON like provisioning: `begin` (name, size_bytes,
  sha256), `complete` (upload_id), `abort` (upload_id).
* `POST /tek/disk/chunk` — raw octet-stream at `X-TEN-Upload` /
  `X-TEN-Offset`, HMAC-signed over the exact bytes, capped at 8 MiB.

`begin` returns the authoritative offset for resumption and deduplicates an
already-completed hash. Chunks must land exactly at the current offset
(`409 OFFSET_MISMATCH` carries the real one). `complete` requires the declared
size, the declared SHA-256 and a successful `qemu-img check`; failures are
`INCOMPLETE`, `HASH_MISMATCH`, `NOT_QCOW2`. Partial files stay `.part`, unknown
ids are `UNKNOWN_UPLOAD` / `UNKNOWN_DISK`, and a full runtime reports
`NO_SPACE` at `begin`. `501 DISK_UPLOAD_UNAVAILABLE` when the session has no
store.

`POST /tek/disk/export` serves files produced by `Export Disk`:

* `{"action":"list"}` — `export_id`, `size_bytes` and SHA-256 (cached beside the
  file; a changed file is re-hashed).
* `{"action":"read","export_id","offset","length"}` — octet-stream, at most
  8 MiB per response, with `X-TEN-Offset`, `X-TEN-Next-Offset`, `X-TEN-Size`
  and `X-TEN-More`. `BAD_RANGE` for an invalid offset/length, `404` for an
  unknown or removed export.
* `{"action":"delete","export_id"}`.

Export ids are validated names inside the export directory, never paths.
`501 EXPORTS_UNAVAILABLE` when the runtime serves no export directory.

## 6D. API key route (`/tek/apikey`)

Same cookie + Origin + HMAC(timestamp + single-use nonce + body) scheme as every
other signed route. Available only when the runtime manages its own API key;
a legacy `TEN_SESSION_SECRET` runtime answers `501 API_KEY_UNAVAILABLE`.

| Action | Result |
|---|---|
| `status` | metadata only: `runtime_id`, `key_version`, `created_at`, `expires_at`, `status`, `needs_rotation`, `storage`, `verifier`, `authenticated_with` |
| `rotate` | rotates the key and returns the new `secret` once, over this authenticated channel |
| `sync` | returns the current `secret` for recovery after a dropped rotation |

While a grace window is open, requests signed with the previous key are
accepted and reported as `authenticated_with: "previous"`. After it closes, the
old key gets `401` everywhere, including `sync`. The key is never logged and
never appears in a URL. See `docs/api-keys.md`.

## 6D. Disk snapshots

`POST /tek/snapshots` — signed JSON with `action` = `list`, `create`,
`restore`, `delete`, `commit`, `verify` (+ `name`, `description`). Snapshots
are QCOW2 overlays on the VM's base disk (`kind = "disk"`; no RAM or device
state). All mutating actions require a stopped VM (`409 SNAPSHOT_VM_RUNNING`).
`delete` refuses the active overlay (`409 SNAPSHOT_ACTIVE`), `commit` refuses
to merge while other overlays exist (`409 SNAPSHOT_DEPENDENTS`), missing names
are `404 SNAPSHOT_NOT_FOUND`, and a session without a disk returns
`501 SNAPSHOTS_UNAVAILABLE`.

## 7. Display channel

v0:

1. The Controller mints a fresh single-use `/tek/kickoff?ts=...&n=...&k=...` URL
   and passes it to the native viewer child over stdin, never argv.
2. The kickoff validates timestamp/nonce/HMAC and single use, then returns `302` to
   `/tek/viewer` with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`.
   It sets `tek_session` as `HttpOnly; Secure; SameSite=Strict; Path=/`, HMAC-bound
   to `session_id` with an absolute 15-minute expiry.
3. `/tek/viewer` requires that cookie and returns a `no-store` page with a
   nonce-gated CSP, `X-Frame-Options: DENY`, and no-referrer. The page supplies
   the derived VNC password to `new RFB(..., {credentials: {password}})` itself;
   no password appears in a URL and no manual VNC prompt is needed.
4. noVNC opens `wss://<host>/websockify` (or `ws://` for loopback development).
   The proxy validates the cookie **before** sending `101 Switching Protocols`,
   re-checks `Origin`, and confirms the session is live. Failure returns
   `401`/`403`; no upgrade occurs.
5. The proxy forwards the upgraded stream to websockify on `127.0.0.1:6081`.
6. Viewer close ends only the viewer child. A new window mints a new kickoff URL
   and reuses the existing session while it remains valid.
7. The runtime never logs the token, cookie, or password; `authproxy.py` and
   `display.py` redact them.

CSRF posture: `/tek/auth` needs a body token the attacker does not possess; the
kickoff GET is single-use, short-lived, `no-store`, and `no-referrer`. The cookie
is `SameSite=Strict`; `Origin` and `Sec-Fetch-Site` are checked on authentication,
WebSocket upgrade, status, and control requests.

VNC (`127.0.0.1:5900`) and websockify (`127.0.0.1:6081`) are loopback-only. The auth
proxy (`127.0.0.1:6080`) is the only tunneled listener.

v1 (WebRTC): DTLS-SRTP protects media end to end; signaling goes through the relay;
TURN is required because quick tunnels do not carry UDP.

## 8. Error codes

| Code | Meaning | Retryable |
|---|---|---|
| `AUTH_REQUIRED` | No token or cookie on a protected endpoint | No |
| `AUTH_EXPIRED` | Token outside its rotation window, or descriptor expired | Yes, re-derive |
| `AUTH_FAILED` | Pairing nonce or fingerprint mismatch, or wrong password | No |
| `SESSION_ENDED` | Session ended, failed, or lost; all credentials invalid | No |
| `FORBIDDEN_ORIGIN` | `Origin` or `Sec-Fetch-Site` check failed on auth or upgrade | No |
| `VERSION_MISMATCH` | Unsupported protocol major | No |
| `RESOURCE_PLAN_UNSATISFIABLE` | Granted plan below guest minimum | No |
| `DISK_FULL` | Free space below required reserve | No |
| `DEPS_FAILED` | Package install failed | Yes |
| `GUEST_BOOT_TIMEOUT` | Guest did not reach ready state | Yes, once |
| `TUNNEL_FAILED` | No public URL produced | Yes, once |
| `EXPORT_FAILED` | Overlay export failed | Yes, if space allows |
| `SESSION_LOST` | Runtime disappeared without `ended` | No |
| `INTERNAL` | Unexpected error | Depends |

## 9. Compatibility

- The controller checks `protocol` before using a descriptor.
- The runtime checks the controller's `hello` version in v1.
- Additive fields are ignored; removals require a major bump.
- The runtime version is reported in the descriptor so the controller can warn about
  known incompatibilities.

## 10. Security properties

Guaranteed by v0:

- No secret, auth token, VNC password, cookie, or full descriptor in the URL, notebook
  output, or logs.
- The descriptor endpoint and the WebSocket both reject unauthenticated requests.
- The WebSocket is validated **before** the protocol upgrade, not after.
- The auth POST and the upgrade enforce `Origin`/`Sec-Fetch-Site` checks (CSRF).
- The controller refuses to connect on a nonce or fingerprint mismatch.
- The pairing nonce is never accepted as authentication by any endpoint.
- Session end invalidates every derived credential immediately.
- The exposed surface is loopback-only except for the tunneled auth proxy.
- A leaked tunnel hostname alone does not grant access; a 256-bit derived token is
  required, and the VNC password is a second layer.

Not guaranteed by v0:

- End-to-end encryption beyond the tunnel's TLS.
- Protection against a compromised notebook-host account or a public notebook.
- Strong authentication from the VNC password alone: 8 characters by protocol limit.
- Replay protection at the RFB layer; the 5–15 minute token window is the only bound.
- Protection against a malicious actor who already holds the session secret.
- Protection against a compromised local machine that can read the injected token.

v1 replaces the VNC password as the primary factor with a relay-issued, short-lived
token and an auth proxy in front of the display.

