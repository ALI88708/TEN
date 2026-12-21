# TEN API Keys — one key per runtime, 7-day lifetime, safe rotation

## 1. What the API key is

The API key **is** the session secret. There is no second credential and no
parallel authentication scheme: `tek_runtime.crypto` keeps deriving the session
cookie, the VNC password, the pairing nonce, kickoff tokens and every HMAC
request signature from the same 32 bytes, with the same HKDF labels as before.

What is new is the key's **identity, metadata, persistence and rotation**:

| Field | Meaning |
|---|---|
| `runtime_id` | `rt_<16 hex>`; unique per runtime, never per provider |
| `key` | 32 bytes from `secrets.token_bytes(32)` (CSPRNG, 256 bits) |
| `created_at` / `expires_at` | Unix timestamps; lifetime is **7 days** |
| `key_version` | increments on every successful rotation |
| `status` | `active` or `revoked` |
| `previous_key` + `grace_until` | the old key, only while its grace window is open |
| `verifier` | HMAC-SHA256(key = runtime_id) over the key — storable instead of the key |

The key is base64url (ASCII, no `+`/`/`). UUIDs and non-crypto randomness are
never used.

## 2. Where the key lives (Provider Compatibility Layer)

`tek_runtime.secret_store.discover_store()` picks the first available store.
TEN Core imports **no provider SDK** — no `kaggle_secrets`, no provider API.

| Store | Capabilities reported | Used when |
|---|---|---|
| `ProviderSecretStore` | persistent, durable across sessions, real secret manager | a provider adapter exposes `secret_store` (`get`/`set`/`delete`) |
| `FileSecretStore` (`~/.ten/.env`, or `$TEN_STATE_DIR/.env`) | persistent, **not** durable across sessions, chmod 600 on POSIX | a writable state directory exists |
| `EnvironmentSecretStore` | **not persistent** | nothing is writable |

A provider adapter is a plain object; it may also set `durable_state_dir = True`
when its disk really survives sessions. Nothing in Core assumes Kaggle, root,
specific environment variables, or a durable disk.

The non-persistent fallback is reported honestly in the notebook log and in the
descriptor's `api_key.storage`, so the user is told to save the key instead of
TEN silently minting a new one on every start. The fallback blob is kept in
process memory, **not** in `os.environ`, because environment variables are
inherited by QEMU and every other child process.

`.env` holds `TEN_RUNTIME_ID`, `TEN_API_KEY`, `TEN_API_KEY_PREVIOUS` (during
grace) and `TEN_API_KEY_META` (JSON metadata). Writes are atomic
(temp file + `fsync` + `os.replace`), permissions are enforced to 0600 on POSIX,
and `.env`, `.ten/`, `apikeys.json` are git-ignored.

## 3. One-time reveal

* **First creation only**: the notebook prints `NEW TEN API KEY` with the key,
  once, with a warning not to share it or publish that output.
* Re-running the cell, reconnecting, or restarting never prints it again.
* The key never appears in logs, exceptions, URLs, query parameters or the
  descriptor. The descriptor carries `api_key` **metadata only** (runtime id,
  version, expiry, storage capabilities, verifier).
* The notebook's *API key status* cell prints runtime id, metadata and storage
  path — never the key.

## 4. Automatic renewal (7 days)

* `KeyManager.ensure()` renews on boot when `now >= expires_at - 48 h`.
  Rotation never happens merely because the Controller restarted.
* After connecting, the Controller renews when the descriptor reports
  `needs_rotation` (or its own vault says the key is inside the 48 h margin).
  A lightweight Tk check every 15 minutes also renews while the Controller stays
  connected, without any notebook-side scheduler or extra provider process.
* Rotation is single-flight (a re-entrant lifecycle lock) and atomic: the new
  state is persisted **first**; if the write fails, the old key stays active and
  nothing is lost.
* Grace windows are bounded: 5 minutes after a live rotation, 1 hour after a
  boot-time renewal, and never more than 24 hours by configuration.

### During rotation
1. The runtime generates the new key, bumps `key_version`, sets a new 7-day
   expiry, and stores the old key with `grace_until`.
2. Derived tokens (cookie, VNC password, kickoff, HMAC signatures) are computed
   from the **new** key immediately; the Auth Proxy accepts requests signed by
   the old key only until `grace_until`.
3. The Controller stores the new key in its vault and uses it from then on.
4. After the grace window the old key is rejected everywhere, and `sweep()`
   removes it from storage.

## 5. Manual rotation — Generate API Key

`Connection → Generate API Key` asks for confirmation, rotates **only the
connected runtime**, updates `created_at`/`expires_at`/`key_version`, and shows
the new key **once** in a dialog with a Copy button. It does not touch VMs,
disks, or any other runtime's key. Automatic renewal stays available; manual
rotation is not the only path.

## 6. Losing the connection mid-rotation

If the response is lost, the Controller still holds the old key, which the
runtime accepts during grace. It calls `POST /tek/apikey {"action":"sync"}` and
receives the current key over the same authenticated channel, then stores it.
Once grace closes, `sync` with the old key returns 401 — recovery is bounded,
never an indefinite back door, and no expired key is accepted forever.

If the key is lost entirely (no persistent storage, session ended), TEN does
**not** invent a way in: the runtime must be started again, and the newly
created key is revealed once for re-pairing.

## 7. Controller vault

`apikeys.json` next to the Controller settings: one entry per `runtime_id`
(key + metadata) plus a host → runtime binding, written atomically. On Windows
10/11 each key is encrypted with **current-user DPAPI** (`CryptProtectData`,
UI forbidden); legacy plaintext vaults are migrated on load and temporary files
contain ciphertext only. On POSIX the existing chmod 600 permission model is
kept. Restarting the Controller or reconnecting to the same host reuses the
stored key instead of generating a new one.

DPAPI protects the file at rest and against other Windows users/offline copies;
it does not protect against malware already running as the same user. A vault
moved to another user or machine is intentionally not decryptable. Migration
cannot wipe old disk sectors, backups, or previously shared plaintext copies.

## 8. Security notes and limits

* Cloudflare Tunnel remains transport only; it is never proof of identity.
* Every key operation requires the session cookie, Origin check, HMAC signature
  with a fresh timestamp and a single-use nonce (replay-protected), plus rate
  limiting.
* Secret comparisons use `hmac.compare_digest`.
* Keys are never placed in URLs. `sync`/`rotate` return key material only to a
  caller that already authenticated with a valid key.
* Windows: the Controller vault uses current-user DPAPI. The runtime `.env` on a
  Windows host still relies on the user-profile ACL; DPAPI does not protect
  against code already running as the same user.
* QEMU, swtpm, websockify and cloudflared are launched with a scrubbed
  environment that omits `TEN_SESSION_SECRET`, `TEK_SESSION_SECRET` and the
  managed key blob; no secret is added to their command lines.
* Rotating the key changes the derived VNC password: an already-connected
  viewer keeps working, a new viewer connection uses the new derivation.
* `revoke()` is a local, programmatic action; a revoked runtime needs a new
  key/pairing, by design.
* A runtime left running beyond expiry **without a Controller** does not rotate
  unilaterally: there would be no authenticated recipient for the new key. Its
  old key expires, and access requires a fresh pairing. This is deliberate, not
  a hidden scheduler failure.
* The first key reveal is notebook output by necessity. Clear that cell's output
  after copying the key and before saving or sharing the notebook; later runs do
  not reveal it again.
