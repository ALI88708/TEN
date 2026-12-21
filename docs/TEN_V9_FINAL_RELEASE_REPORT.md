# TEN V9 Final — Release Report

**Build:** 9.1.0 (V9 Final development), source tree `TEN-V9-Dev`.
**Baseline preserved:** `ten/9` protocol, `tek_*` imports, existing entry points,
Alpine/Ubuntu boot flow, native Windows viewer, TEN identity.
**Backup before this work:** `Emv/backups/TEN-V9-Final-9.1.0-backup-20261212.zip` (+SHA-256).
**Not published:** no GitHub release, no tag, no push.

## 1. Architecture summary

- `ten-core`: capability model, TUEL, Provider Compatibility Layer, adapters.
- `ten-runtime`: resource discovery, QEMU (KVM/TCG), ISO manager, QCOW2 disk
  lifecycle, **disk upload store**, **snapshot manager**, Auth Proxy, tunnels,
  viewer, terminal, watchdog, VM operations, tuning and GPU tiers.
- `ten-controller`: Windows/Tk Controller, native VNC child, dashboard,
  Connection, Control Panel, Settings, **Info**, **QCOW2 library/picker**,
  **Snapshots dialog**, **Plugin manager + isolated plugin host**.

## 2. Implemented features (this cycle)

### TEN SENTRY
- Per-VM TAP + /30 + nftables + NAT + gateway dnsmasq for normal public egress
  with host/provider/VM isolation, anti-spoofing and guest IPv6 enforcement.
- Capability discovery, fail-closed QEMU fallback to `restrict=on`, actual
  ruleset health checks, watchdog escalation, and verified owned-resource
  cleanup. Controller shows SENTRY/gateway/firewall/Internet/IP/DNS status.
- 54 SENTRY tests passed and 1 real-Linux test skipped in the dedicated suite.
  Real Linux/VM/provider and performance tests remain **Not Executed** here;
  see `docs/sentry/README.md`.

### QCOW2 Manager
- `Documents/TEN QCOW2 FILES` library (registry-resolved Documents), `index.json`.
- Validation without qemu-img (QCOW2 header) plus qemu-img when available.
- Import: validate → temp copy → SHA-256 re-check → atomic publish; no silent
  overwrite; traversal-proof names.
- Guest dialog **Or use QCOW2 file**: library list, native browse, import,
  refresh; boots a disk instead of an ISO (`disk_id`, no `-cdrom`).
- Signed resumable upload (`/tek/disk`, `/tek/disk/chunk`): server offsets,
  dedup by hash, per-chunk cap, free-space check, SHA-256 + qemu-img on
  completion, partial files never bootable, fresh cookie per request.
- **Export download** (`/tek/disk/export`): signed list/read/delete, 8 MiB
  ranges with a cached SHA-256 per file, and **Download from runtime…** in the
  QCOW2 dialog. Downloads resume from a local `.part`, verify the runtime's
  SHA-256 and the QCOW2 header, never overwrite a library disk, and publish
  atomically. This removes the need to extract a guest disk through the
  notebook provider's Output tab.
- **Export QCOW2 file** in the guest display window: one click runs Export Disk,
  polls the real status, downloads the new export into the library and opens the
  folder in Explorer. The page reaches the Controller through a token-guarded
  loopback bridge (pywebview API → `127.0.0.1`), so the signing secret never
  enters the web page.

### Disk snapshots
- Overlays on the base disk (no chains), metadata in `<disk>.snapshots/`.
- Create/list/restore/delete/commit/verify; stopped-VM required; active-delete
  and commit-dependency protection; restores never delete previous state.
- Explicitly disk-only (`kind = "disk"`), never sold as RAM/device snapshots.
- Signed `/tek/snapshots` route + Controller dialog.

### Plugin system
- Manifest validation, permission vocabulary, grant/revoke UI, per-call
  permission re-check, audit log, static safety policy, environment scrubbing
  for child processes.
- Real process isolation with a JSON stdio API and declarative UI pages.
- Manager UI (install/update/enable/disable/permissions/uninstall) and
  `examples/plugins/hello-ten`.

### Info tab
- Start VM removed; Info shows application/controller/runtime/virtualization/
  storage/extensions/about with real data and "Not Available" for unknowns.

### Fixes carried from live testing (9.1.0)
- `awaiting_config` descriptor no longer rejected by the Controller.
- Impossible provisioning plans rejected (400) without consuming the slot or
  crashing the notebook cell.
- Guest dialog `_name` shadowing, GPU label leaking into the mode, plugin list
  selection loss on refresh.
- Secure Boot firmware missing on the host no longer kills the session: UEFI is
  retried without Secure Boot, with a warning in the notebook log and
  `security_profile.secure_boot = {requested, active}` in the descriptor.

## 3. Security changes

- New endpoints reuse the same cookie + Origin + HMAC(timestamp + single-use
  nonce + body) scheme; upload chunks are signed over the exact bytes.
- No client paths accepted: `disk_id`, snapshot names and export ids are
  server-validated; upload names must be plain basenames; disk ids are
  server-generated; export reads are bounded ranges inside one directory.
- Downloads never publish unverified bytes: SHA-256 must match the runtime's
  and the file must parse as QCOW2, otherwise the partial file is removed.
- API keys are per-runtime with 7-day rotation; the Controller vault uses real
  Windows DPAPI (verified on this machine), rotations are single-flight, and
  QEMU/swtpm/websockify/cloudflared children receive secret-scrubbed env.
- The display window's export button never sees the signing secret: it calls a
  pywebview API that forwards to a loopback-only, ephemeral-port bridge guarded
  by a constant-time-compared per-launch token.
- Plugin children receive a scrubbed environment (no inherited `TEN_*` or user
  credentials), a permission-gated API, and no input events.
- Static plugin policy bans global input capture, credential/session
  harvesting, disabling security, and loading other plugins.
- Existing hardening kept: restricted guest networking, seccomp, VNC/QMP
  loopback, relay CA pinning, signed one-shot provisioning.

## 4. Automated test results (this machine, Windows)

| Suite | Result |
|---|---|
| `ten-runtime` | **525 passed, 41 skipped** |
| `ten-controller` | **331 passed, 2 skipped** |
| `test_notebook_release.py` | **5 passed** (embedded wheels match `dist/`) |

New coverage includes: QCOW2 header validation and import (13), upload client
against a real `DiskStore` (6), runtime disk store (10), disk HTTP routes (8),
**export download: runtime store, signed HTTP route and resumable controller
client (23)**, the **one-click Export QCOW2 file flow: bridge auth/state, export
+ download ordering, launcher env transport, viewer DOM wiring (11)**, snapshot
manager (12), snapshot HTTP route (6), plugin
manifest/policy (14), plugin manager incl. a **real isolated subprocess round
trip** (12), and GUI tests for the QCOW2 picker, export download, disk
provisioning payload, Info view, snapshots dialog, plugin manager and
declarative plugin pages.

Negative paths tested: corrupt/truncated/unsupported QCOW2, insufficient free
space, offset mismatch, hash mismatch, incomplete upload, snapshot while
running, deleting the active snapshot, commit with dependents, failed create,
corrupt snapshot, unknown disk id, missing/invalid manifests, unsupported
permissions, policy violations, runtime permission denial, inherited-secret
scrubbing.

## 5. Real-environment results

- User-verified on Kaggle: control plane start, `awaiting_config` descriptor
  fetch, guest picker, signed provisioning reaching the runtime (Ubuntu), and
  the oversized-disk plan error — which led to the fixes above.
- **Not executed here:** live multi-GB QCOW2 upload **or export download** over a
  tunnel, snapshot restore on a real QEMU disk, third-party plugin in
  production, the ten-OS boot matrix, KVM/VFIO passthrough, live Cloudflare
  path. SENTRY real Linux/nftables/VM/provider isolation and performance tests
  are also **Not Executed** on this Windows machine. These remain **Not
  Verified**, not passed.

## 6. Windows 10 compatibility

- Tk-only UI; no Windows 11 APIs. Documents resolved through the Shell Folders
  registry key with a `~/Documents` fallback. QCOW2 validation needs no QEMU on
  the Controller. Python 3.11+ (developed on 3.14). Editable install works from
  the source tree; the wheel installs `ten-controller`/`tek-controller` entry
  points and `python -m tek_controller`.

## 7. Known limitations

See `docs/limitations.md`. Highlights: no live provider verification for the
new subsystems yet; plugin process isolation is not an OS sandbox; snapshots
are disk-only and not backups; container providers cannot pass a GPU through;
QEMU/qemu-img absent on this Windows Controller (header validation used).

## 8. Release readiness

- All automated suites green on this machine; wheels and the release archive
  rebuilt (`dist/`, `TEN-9.1.0-release.zip`), notebook re-embedded and verified.
- No known open Critical/High issue in the reviewed code paths.
- Remaining work is verification on real providers, not unimplemented features.
- This is a development build prepared for release, **not** a published release.
