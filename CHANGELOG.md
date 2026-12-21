# Changelog

## Repository upload preparation (unreleased)

- Made the runtime test suite cross-platform: POSIX-only PTY/Bubblewrap tests
  skip on Windows and the scratch-directory fallback test checks the portable
  behavior instead of assuming `/tmp`.
- Tracked the `dist/platform/` install bundles in Git while keeping other build
  output ignored, and added `.gitattributes` so shell installers keep LF endings
  and the Windows launcher keeps CRLF.
- Added Linux and macOS bundle install instructions to the README.

## Remote terminal sandbox hardening (unreleased)

- Replaced the terminal's direct host Bash with a fail-closed Bubblewrap shell:
  isolated user/mount/PID/network namespaces, UID/GID 65534, dropped Linux
  capabilities, read-only system commands, a single writable notebook workspace,
  private 512 MiB `/tmp`, temporary home, cleared environment, bounded per-process
  limits, and at most two concurrent shells. No unrestricted fallback is permitted.
- Improved the Controller terminal heading and clarified that the shell is
  sandboxed, network-isolated, provider-side, and not the guest OS or SSH.
- Added sandbox policy tests, dependency/fail-closed tests, and provider manual
  acceptance steps. Full release-level Bubblewrap execution is still unverified
  because Bubblewrap is unavailable in the build environment; provider testing
  remains required.

## TEN V9 Final development — QCOW2, disk snapshots, plugins, Info (unreleased)

### Windows bundle: include the API-key paste control

- The Windows platform bundle had a stale Controller wheel: unlike the main
  wheel/source, its Connection view omitted `Paste Key`. Thus the managed API
  key printed by the notebook had no visible paste button in that install.
- Rebuilt the Controller wheel and synchronized platform installation bundles
  from the current release wheels (Windows, Linux, macOS). The button is beside
  `Copy` and before `Show`; host paste remains separate.
- Verification: controller suite and fresh-wheel content checks are recorded
  in the delivery report.



### V7 audit: preserve and explicitly activate all requested fixes

- Audited the previous v6 ZIP rather than assuming its contents: all requested
  credentials, Paste Key, ISO picker, wheel, installer, license, and launch-path
  fixes were present in the archive; 15/15 artifact checks passed.
- Made the Paste Key widget explicitly `state="normal"` and added a release
  audit tool that checks notebook placeholder safety, embedded wheel parity,
  controller wheels, regression fixes, installers, and the Windows launcher.
- Hardened the Windows launcher to use a bundle-local venv, force-install the
  bundled wheels, print the imported module path and `Paste Key control: True`,
  and refuse to start when that feature is absent.
- Verification: release audit 23/23; full suites core 36/3 skipped, controller
  281/79 skipped, runtime 578/28 skipped, mesh 43/0 skipped; dedicated paste,
  ISO prompt, and packaging tests 27 passed. Windows GUI launch remains Not Verified.

### Windows update launcher: verify the active Controller before launch

- Added `dist/platform/windows/update-and-run.cmd` to force-install the bundled
  wheels into the per-user venv, verify that the active module contains the
  `Paste Key` control, and launch that exact Python environment. It stops with
  an explicit error rather than silently launching stale code.
- The script supports a custom venv `python.exe` as its first argument.

### Per-user installer: update existing TEN Controller installations

- The per-user installers could leave a previously installed 9.1.0 wheel in place: pip considered the version current and skipped the rebuilt wheel.
- Windows, Linux, and macOS installers now pass `--force-reinstall` when applying the bundled wheels, so rerunning an installer updates same-version packages too.
- Added a packaging regression test for all three installers.

### Connection: paste the notebook API key

- The managed-API-key flow had no input path: the secret field was
  read-only and Generate Secret only creates a *new* random secret, so
  the key printed once by the notebook could never reach the Controller
  (pair mismatch +401 for every first connection).
- New `Connection → Paste Key` (plus Ctrl/Cmd+V on the field) parses the
  clipboard with `crypto.parse_secret_text`: raw key, full
  `api_key = ...` line, padded or unpadded base64url, stray whitespace.
- The expected pair code updates on paste, so it can be verified against
  the notebook output before fetching;401 guidance and onboarding help
  text now describe both flows (Paste Key default, TEN_SESSION_SECRET
  legacy).
- Verification: controller 271 passed +79 skipped, incl.11 new paste
  parser tests.

### Provider independence (TEN = Temporary Environment for Notebooks)

- Removed the Kaggle integration from the product root: no `kaggle_secrets`,
  no `UserSecretsClient`, no `google.colab`, no `/kaggle/*` paths in
  Core, Runtime, Controller, notebook bootstrap, tools, or CI.
- New `tek_runtime.paths`: provider-neutral scratch/export resolution
  (`TEN_SCRATCH`/`TMPDIR`//tmp and `TEN_EXPORT_DIR`/working dir), used by
  disk, disk_export, fetch_iso, iso_manager, metrics and session.
- Unified external-secret policy in `tek_runtime.secret_store`:
  environment → registered adapter store (`register_secret_provider`) →
  managed API key. A broken secret manager is skipped, never fatal.
- `tek_runtime.detect.host_diagnostics()` = TEN HOST DIAGNOSTICS: cgroup
  v1+v2, CPU/RAM/disk, KVM, QEMU arches, isolation, root, package
  managers, localhost ports — offline-safe and provider-name-free.
- Capability layer extended (`temp_storage`, `ports`, `package_install`,
  `background_processes`, `session_persistence`, `secret_storage`) and
  populated by `environment_capabilities()` from injected probes.
- `docs/provider-adapters.md`: add a provider without touching Core;
  registry + duck-typed runtime contract documented and test-proven.
- Notebook: Kaggle metadata removed, credentials cell provider-neutral,
  TEN HOST DIAGNOSTICS cell, generic examples; embedded wheels rebuilt
  from current source and re-embedded.
- Verification: core 36+3, controller 260+79, runtime 578+28, mesh 43
  (917 passed / 110 skipped / 0 failed), incl. 30 new provider-
  independence tests.

### Provider-neutral license notice and notebook portability

- LICENSE now carries an explicit third-party provider disclaimer: users
  alone are responsible for choosing providers whose terms and applicable
  laws are compatible with this tool; the authors are not liable for use
  on legally incompatible providers.
- Notebook host support is no longer Kaggle-shaped: host diagnostics
  detect Kaggle/Colab/Binder/any Jupyter, secret loading tries the
  Kaggle and Colab secret managers before falling back to the
  environment, and scratch probing honours TEN_SCRATCH, Kaggle dirs,
  Colab /content, then /tmp.
- User-facing messages and docstrings no longer say “Kaggle” where any
  notebook host is meant (kernel-restart hint, ISO path validation,
  Windows/TCG warning, disk persistence note, relay docs).
- Verification: core 31 passed + 3 skipped, runtime 556 passed + 28
  skipped, controller 257 passed + 79 skipped, mesh 43 passed,
  notebook release tests included in the runtime suite.

### Cross-platform Controller and packaging

- New `tek_core.platform` abstraction for directories, processes, native display
  and QEMU capability probes. Native display uses WebView2/WebKitGTK/WKWebView;
  unsupported backends fail explicitly instead of opening a browser tab.
- Per-user Windows/Linux/macOS install bundles, reproducible build script and a
  Windows/Linux/macOS CI matrix. Tunnel logs now use a portable temp path.
- Verification: core 32 passed, runtime 525, controller 331 passed + 2 skipped, MESH 43, notebook 5
  (counts aligned with TEN_V9_FINAL_RELEASE_REPORT.md);
  PowerShell and shell installer syntax checks pass. Real Linux/macOS execution
  remains Not Run. See `docs/cross-platform-final-report.md`.

### TEN MESH (isolated prototype)

- New `packages/ten-mesh` prototype: direct and 2/3-relay routes over local real
  TCP, sealed route extension, Ed25519 identities, ephemeral X25519 + HKDF +
  ChaCha20-Poly1305, E2E sessions, replay rejection and secure migration.
- Adaptive performance/balanced/private/maximum policies with privacy-gated
  route selection, workload metrics and no direct downgrade.
- Phase 5 hardening: operator trust/independence attestation, route ownership,
  resource bounds, replay caches, hysteresis, structured diagnostics, and a
  repeatable independent-host harness. 43 prototype tests passed (including 5
  real multi-process tests); local benchmark results are in `docs/mesh/`.
- No production transport switch, external provider,
  multi-server deployment, anonymity claim, or performance benchmark. See
  `docs/mesh/README.md` and `docs/mesh/implementation-report.md`.

### TEN SENTRY — secure guest Internet

- Per-VM unbridged TAP, unique /30, nftables INPUT/FORWARD isolation, exact
  source/TAP anti-spoofing, NAT, and per-VM dnsmasq for DHCP/DNS. Public TCP/
  UDP/QUIC/ICMP egress is allowed; host, private, metadata and unsolicited
  inbound traffic is denied. Guest IPv6 is disabled and dropped.
- Capability discovery for CAP_NET_ADMIN/nftables/TAP/dnsmasq, integrated with
  the existing environment model and Control Panel health cards.
- Fail-closed QEMU integration: a verified gateway is required before TAP use;
  any setup/health failure falls back to `restrict=on`, never unrestricted
  slirp. Watchdog monitoring and verified cleanup are included.
- Real Linux/VM/provider/performance verification remains pending; see
  `docs/sentry/README.md` and `docs/sentry/phase-0-audit.md`.

### Universal API keys (per-runtime secrets)

- The API key **is** the session secret: HKDF labels, cookies, VNC password,
  kickoff tokens and HMAC signing are unchanged. No parallel auth scheme.
- One 256-bit CSPRNG key per `runtime_id`, with `created_at`, `expires_at`
  (7 days), `key_version`, `status` and an HMAC verifier bound to the runtime.
- Provider-agnostic storage via capability discovery: provider secret manager →
  `.env` (atomic, chmod 600) → process memory. No Kaggle SDK in TEN Core;
  non-persistent storage is reported instead of silently re-keying.
- New key revealed **once** in the notebook; never logged, never in URLs or in
  the descriptor (which carries metadata only).
- Automatic renewal 48 h before expiry, atomic and single-flight; old key valid
  only inside a bounded grace window (5 min live, 1 h after boot renewal).
- New signed `/tek/apikey` route: `status`, `rotate`, `sync` (recovery after a
  dropped rotation, grace-bounded).
- Controller vault (`apikeys.json`, atomic, chmod 600 on POSIX) keeps the key
  per runtime across restarts and reconnects; **Generate API Key** button with
  confirmation and a one-time reveal dialog. On Windows the vault now encrypts
  each key with current-user DPAPI and migrates legacy plaintext entries.
- Hardening: concurrent rotations coalesce, the Controller has a single-flight
  15-minute renewal check while connected, reconnecting after a boot renewal
  syncs the current key instead of saving the old one, and QEMU/swtpm/
  websockify/cloudflared children receive a secret-scrubbed environment.

### QCOW2 Manager

- Local library at `Documents/TEN QCOW2 FILES` (real Documents folder from the
  Windows Shell Folders key), with `index.json` import records.
- QCOW2 validation that does not require qemu-img on Windows: header parsing
  (magic, v2/v3, virtual size, truncation, backing-file detection), plus
  `qemu-img check`/`info` when available. Invalid or partial files are rejected
  with stable codes.
- Safe import: validate first, copy to a temp file, verify SHA-256 of the copy,
  atomic publish, no silent overwrites, sanitized traversal-proof names.
- Guest dialog gained **Or use QCOW2 file**: library picker with sizes and
  versions, native Explorer browse, import, refresh.
- New signed, resumable upload channel (`/tek/disk`, `/tek/disk/chunk`):
  server-authoritative offsets, deduplication by hash, per-chunk cap, free-space
  check, SHA-256 + qemu-img verification before a disk id exists. Partial files
  are never bootable. Provisioning accepts `disk_id` and boots without an ISO.
- Uploads mint a fresh session cookie per request, so multi-GB transfers do not
  hit the 15-minute cookie expiry.
- **Download exports to Windows**: `/tek/disk/export` (signed list/read/delete,
  bounded 8 MiB ranges, SHA-256 cached per file) plus **Download from runtime…**
  in the QCOW2 dialog. Downloads resume from a local `.part`, verify the
  runtime's SHA-256 and the QCOW2 header before publishing, never overwrite a
  library disk, and record the import in `index.json`.
- **Export QCOW2 file** button in the guest display window (next to Reconnect):
  stops nothing itself, asks the runtime to export the disk, polls the real
  operation status, then downloads the new export into
  `Documents/TEN QCOW2 FILES` and opens that folder in Explorer. The runtime
  still refuses a running VM (`VM_MUST_BE_STOPPED`), and the button reports it.

### Disk snapshots

- QCOW2 overlays on the base disk (no chains): create, list, restore, delete,
  commit, verify, persisted in `<disk>.snapshots/index.json`.
- Strictly disk state (`kind = "disk"`), never presented as RAM/device state.
- Stopped-VM enforcement, active-overlay delete protection, commit dependency
  protection, and restores that never delete the previous state.
- New signed `/tek/snapshots` route and a Controller Snapshots dialog
  (dashboard button), with creation time, size and active marker.

### Plugin system

- Manifest validation, permission vocabulary, explicit grant/revoke UI, and a
  second permission check on every API call, all written to `audit.log`.
- Plugins run in a **separate Python process** with a JSON stdio API; they never
  see the app, secrets, cookies or user input events. The documentation states
  plainly that process isolation is not an OS sandbox.
- Static policy refuses global input capture, credential/session harvesting,
  disabling security, and loading other plugins.
- Declarative UI pages rendered by TEN (labels, entries, buttons) with action
  events; VM status/actions, storage/provider info, limited settings.
- Manager UI: install, update, enable, disable, permissions, uninstall.
  Example plugin in `examples/plugins/hello-ten`.

### UI

- **Start VM** tab replaced by **Info**: application, controller, runtime,
  virtualization, storage, extensions and about, with real values and
  "Not Available" for unknowns. VM starting stays in the guest dialog.
- Fixed the guest/snapshot/plugin dialogs shadowing Tk's internal `_name`
  attribute (which broke `destroy()`), and the plugin list losing its selection
  after every refresh.

## TEN V9.1 — Controller-driven guests, autotune, GPU tiers, relay TLS pinning

### New: Controller chooses the OS (`await_guest`)

- `main(await_guest=True)` starts only the control plane, publishes
  `guest.state = awaiting_config`, prints host/pair, and waits (default 30 min).
  ISO download, disk creation and QEMU start happen only after the Controller
  sends one signed `POST /tek/provision` request.
- The provisioning channel is HMAC-SHA256 signed with a session-derived key,
  bound to timestamp + single-use nonce + exact body, capped at 16 KiB, and
  still requires the session cookie and Origin check. Provisioning is accepted
  exactly once; replays return `409 REPLAYED`.
- Payloads are a strict whitelist: no raw QEMU arguments, no host paths, no PCI
  IDs, and no remote guest-internet mode. HTTPS ISO URLs are required unless a
  SHA-256 pins the image.
- The Controller gained a local guest catalog (`%APPDATA%/TEN/guests.json`), a
  guest picker dialog, and a polling flow that enables Open Display only when
  the guest is really booting. `awaiting_config`/`provisioning` are new guest
  states; the old fixed-ISO flow is unchanged.

### New: QEMU autotune

- `tek_runtime.tuning` probes KVM, CPU, RAM, io_uring, seccomp and render nodes,
  then builds an explicit profile (`balanced`, `performance`, `stability`,
  `isolation`) and prints every choice with its reason.
- Tuned sessions use explicit CPU topology, `-no-user-config`, `virtio-rng`,
  UTC drift-fix RTC, disk `cache=none` + `aio=io_uring` (or `threads`) with
  discard/unmap, and guest IPv6 disabled. `autotune()` is exported for the
  notebook's dedicated autotune cell.
- One safe retry exists for performance/display features only. Security
  settings and a requested physical GPU are never silently downgraded.

### New: honest GPU tiers

- `tek_runtime.gpu` classifies the host as `vfio`, `container-only` or `none`,
  and resolves `auto`, `off`, `passthrough-compute`, `passthrough-display`, or
  `virgl`. Unavailable modes fail loudly with the exact blockers.
- Passthrough binds the GPU and its audio function to `vfio-pci`, requires an
  isolated IOMMU group and root, refuses the host's boot GPU by default, and
  restores the original driver on stop, failure and rollback.
- Container providers (Kaggle, ModelScope, Modal) report the GPU as host-only;
  nothing is faked inside the guest. The descriptor advertises
  `available_modes`, so the Controller only offers what the host can do.
- The Controller offers GPU/tuning choices per guest, and the notebook prints
  the GPU tier and its limitations in the autotune cell.

### Fixed

- Export right after a guest `poweroff` failed with `VM_MUST_BE_STOPPED` because
  the QEMU process had not exited yet. Export now waits up to 15 s for the
  process to die, and if the VM really is still running the error names the QEMU
  pid/state and points at the Controller's Shutdown action. The viewer's export
  button also explains that closing the window does not stop the VM.
- A requested Secure Boot on a runtime without a Secure Boot OVMF build failed
  the whole session (`RuntimeError: Secure Boot OVMF firmware was not found`).
  The runtime now retries plain UEFI, logs the warning in the notebook, and
  publishes `security_profile.secure_boot = {requested, active}` so the drop is
  visible rather than silent. Windows 11 still requires a host with Secure Boot
  firmware.
- The Controller rejected the `awaiting_config` descriptor: the runtime
  correctly publishes an empty `resources` object (no VM exists yet), but the
  parser demanded a positive `vcpu`. The Controller now accepts an absent plan
  in that state, still rejects malformed or partial values, and shows the guest
  allocation as pending instead of a bogus number. This unblocked the whole
  Controller-driven provisioning flow end to end.
- Resource validation errors now report the received value and JSON type
  (for example `resources.vcpu must be a positive integer (got string '4').`)
  instead of only the field expectation.
- An unsatisfiable provisioning plan (for example a 20 GB guest disk on a host
  that can grant 15.6 GB) used to be accepted, then crashed the notebook cell
  with `PlanError`. The runtime now validates the plan in the provisioning
  handler and returns `400 DISK_EXCEEDED` / `RAM_EXCEEDED` / `BAD_GUEST`
  without consuming the one-shot slot, so the Controller can lower the values
  and retry on the same session.
- The Controller mirrors that disk rule, shows the host maximum in the guest
  dialog, and refuses an oversized disk before sending anything. This turned
  an opaque Cloudflare 530 into an actionable message.
- Fixed the guest dialog shadowing Tk's internal `_name` attribute, which made
  `destroy()` raise after a successful boot, and separated the GPU combobox
  label from the GPU mode value (the label could leak into the request and
  fail validation).

### Security: authenticated relay TLS

- frps now gets a per-session CA + server certificate and
  `transport.tls.force = true`, so plaintext frpc connections are rejected.
- frpc pins that CA through `transport.tls.trustedCaFile` and `serverName`
  (previously TLS was on but the server identity was not verified). Legacy
  controllers without a CA still work and are reported as unverified.
- `cryptography` is a new Controller dependency. Certificates and keys are
  temporary and deleted when the relay stops.

## TEN V9 Final — 9.0.0 (2026-12-11)

This release hardens the approved TEN V9 tree without changing the `ten/9`
protocol, `tek_*` imports, compatibility entry points, or the working Alpine
window/input architecture. Public release automation was not performed.

### Security

- Added an explicit guest network profile. `restricted` is the default and uses
  QEMU user networking with `restrict=on`; `user` and `none` are explicit
  alternatives.
- Enabled QEMU seccomp by default with obsolete-syscall, privilege-elevation,
  spawn, and resource-control restrictions.
- Rejected raw QEMU options that could expose VNC/QMP, replace managed disks or
  networking, disable isolation, or attach host devices/shared folders.
- KVM auto-selection now requires read/write access to `/dev/kvm`, not merely a
  device node.
- Added platform, namespace/cgroup/seccomp observations and a security profile
  to provider capabilities. QEMU acceptance is reported separately from live
  isolation verification.
- Prevented SSH destinations beginning with `-` from becoming command options.
- Removed URL credentials/query data from default ISO display names and enforced
  exactly one ISO source. Remote HTTP ISO downloads now require a valid SHA-256;
  loopback HTTP remains available for local development.
- Removed internal exception text from metrics errors and made error JSON
  responses `no-store`.
- Pruned expired rate-limit entries and disabled trusted Cloudflare client-IP
  headers for generic relay connections.
- Required a real backend HTTP 101 response before starting the VNC WebSocket
  pipe.
- Alpine checksum mismatches in the notebook now stop execution instead of
  being caught and downgraded to a warning. ISO redirects are HTTPS-only, so
  they cannot downgrade a secure download to HTTP.
- Final independent review fixes: restore running state after failed shutdown,
  preserve immediate websockify exit codes, report failed Windows tree kills,
  hide stale VNC overlays after late connection, and reap terminals when the
  WebSocket handshake fails.

### Reliability and storage

- Fixed TUEL timeout/cancellation on Windows, including descendant process-tree
  termination with `taskkill /T /F` and safe direct-kill fallback. POSIX process
  groups remain supported.
- QEMU stop escalation now raises on failure and keeps a still-live process
  tracked instead of falsely reporting a clean stop.
- Session watchdog/wait/metrics distinguish QEMU process liveness from QMP
  responsiveness.
- Failed session stops clean remaining services, remain `FAILED`, and retain a
  live session reference for an explicit retry.
- Disk create/export uses temporary files and atomic publication. Existing
  disks/exports survive failed overwrite attempts; export output is validated
  before publication; existing disks are validated before reuse.
- ISO downloads use partial files and bounded, protocol-restricted curl calls;
  cache names include a complete-URL digest to prevent basename collisions.
- Existing cloudflared executables must answer `--version`; downloads are
  bounded and HTTPS-only.
- Display startup failures reap the child. Terminal children are terminated and
  reaped with escalation. Operation waits return the requested operation's
  result rather than a newer current operation.
- Watchdog recovery resets the consecutive restart budget. Generic relay URLs
  retain non-default ports.

### Native VNC and Controller

- Reconnect and Fullscreen now work even if the noVNC module fails to load.
- Ctrl+Alt+Del is connection-gated and reports send errors without freezing.
- Fullscreen Promise denials and authentication/connection states are reported
  honestly.
- Metrics polling no longer overlaps slow requests or leaves stale host values
  after a failure. QMP unresponsiveness is distinct from a stopped VM.
- Declared the existing terminal's `websocket-client` dependency and made its
  heading provider-neutral.
- Added executable JavaScript control tests for module failure, CAD, Fullscreen,
  Reconnect, and disconnect behavior.

### Packaging and documentation

- Rebuilt all three wheels and re-embedded the runtime/core wheels in the
  notebook. Repository metadata and documentation now use
  `https://github.com/ALI88708/TEN`.
- Clean-installed all packages in a path containing spaces, verified imports,
  CLI versions, GUI smoke, `pip check`, and clean uninstall.
- Third-party dependency audit: no known vulnerabilities found.
- Added the Final audit, VNC, OS/storage, and release reports. Updated README,
  limitations, OS evidence, and live verification instructions.
- Preserved TEN V9 version `9.0.0`, `ten-*` distributions, `tek_*` imports,
  `ten/9`, and both `ten-controller` / `tek-controller` commands.

### Additional POSIX review fixes (audit continuation, 2026-12-11)

- `_terminate_process` now reads `pid` defensively, so the terminal cleanup
  path cannot crash with `AttributeError` on Popen-like objects that lack a
  `pid` attribute (real `subprocess.Popen` behavior is unchanged). This fixes
  two terminal regression tests that failed on POSIX.
- The capabilities round-trip test now removes the `os.geteuid` probe on
  platforms that expose it, so `root=None` deterministically exercises the
  "root cannot be observed" (`unknown`) path instead of resolving to a real
  observation.
- All three wheels were rebuilt from this source and the notebook's embedded
  core/runtime wheels were re-embedded to match byte-for-byte.

### Not verified in this run

No live provider/QEMU guest was available. Post-change Alpine boot, guest
keyboard/mouse, live WebView2 input, guest network isolation, real QCOW2
conversion/restore, and the ten-OS matrix remain NOT VERIFIED. Automated tests
are not represented as substitutes for those runs.
