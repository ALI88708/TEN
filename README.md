# TEN V9 Final — Temporary Environment for Notebooks

TEN manages remote temporary environments and QEMU virtual machines. The Windows
machine is the Controller and display/input terminal; compute is supplied by the
selected remote provider. **TEN is not Kaggle-specific and is not Jupyter-only.**

Kaggle is one possible notebook integration. Hosted notebooks, remote Linux
servers/VPS, cloud VMs, and other environments are supported only through the
mechanisms they actually expose. TEN never assumes SSH, a public IP, an API,
Docker, KVM, root, persistent storage, or a long-running session.

## Packages

| Package | Role |
|---|---|
| `packages/ten-core` | TEN Core, capability model, TUEL, Provider Compatibility Layer, notebook/SSH adapters |
| `packages/ten-runtime` | Provider-side resource discovery, QEMU/QMP, QCOW2, session/watchdog, tunnels, Auth Proxy, viewer, terminal, metrics, controls |
| `packages/ten-controller` | Windows/Tk Controller, native Window VNC child process, dashboard, settings, notebook snippet, authenticated clients |

The `tek_*` import names and `ten/9` protocol (including `/tek/*` routes and
`tek/v0` KDF labels) are preserved for compatibility; TEN is the official
product and distribution name. The product release and package versions are
**9.1.0 (TEN V9 Final development: QCOW2 manager, disk snapshots, plugin system,
Info view, Controller-driven guests, autotune, GPU tiers, pinned relay TLS)**.

## V9 Final development highlights

- **Cross-platform Controller** — a Platform Abstraction Layer for Windows,
  Linux and macOS paths, processes, QEMU probes and native display (WebView2 /
  WebKitGTK / WKWebView), plus per-user install bundles and a CI matrix. Only
  Windows 10 is physically verified here; see `docs/platform-compatibility.md`
  and `docs/cross-platform-final-report.md`.
- **TEN MESH (prototype)** — isolated adaptive direct/multi-hop routing with
  signed relay identities, per-hop and end-to-end encryption, sealed route
  extension, replay protection, and local real-TCP tests. It is not a production
  transport yet. See `docs/mesh/README.md`.
- **TEN SENTRY** — per-VM secure Internet via TAP + nftables + NAT + gateway
  DNS, with host/provider/VM isolation, anti-spoofing, fail-closed health and
  Controller status cards. Real Linux/VM verification is documented separately
  in `docs/sentry/README.md`.
- **Universal API keys** — one 256-bit key per runtime, 7-day lifetime with
  automatic renewal, provider-agnostic storage (secret manager → `.env` →
  memory), one-time reveal, and **Generate API Key** in the Controller. The key
  is the existing session secret, so the protocol is unchanged. See
  `docs/api-keys.md`.
- **QCOW2 Manager** — local `Documents/TEN QCOW2 FILES` library, header/qemu-img
  validation, safe import, and **Or use QCOW2 file** in the guest dialog with a
  signed, resumable upload to the runtime; **Export QCOW2 file** in the guest
  display window (next to Reconnect) runs Export Disk → download → opens the
  library folder, and **Download from runtime…** saves an exported disk back to
  the library with SHA-256 and QCOW2 verification. See
  `docs/qcow2-manager.md`.
- **Disk snapshots** — QCOW2 overlays with create/list/restore/delete/commit/
  verify, stopped-VM and dependency safety. See `docs/snapshots.md`.
- **Plugin system** — process-isolated plugins with manifests, explicit
  permissions, a static safety policy and an audit log. See `docs/plugins.md`
  and `examples/plugins/hello-ten`.
- **Info tab** replaces Start VM: real application/controller/runtime/storage
  information, with unknowns shown as Not Available.

## Install TEN Controller on Windows

Python 3.11+ and Microsoft Edge WebView2 Runtime are required. The
official supported range is Python 3.11-3.14: 3.11 is the declared and
tested minimum, and CI tests 3.11, 3.12, 3.13 and 3.14.

```powershell
cd <source-checkout>
python -m pip install --no-cache-dir -e .\packages\ten-core -e .\packages\ten-controller
python -m tek_controller --version
python -m tek_controller --smoke
python -m tek_controller
```

To run the Controller bundled in this ZIP without relying on a previously
installed TEN shortcut or Python environment, close any open Controller, extract
the ZIP, and run `dist\platform\windows\update-and-run.cmd`. The launcher
creates/reuses a bundle-local virtual environment, installs the bundled TEN
wheels, verifies the imported module contains `Paste Key`, then launches that
exact environment. For a custom venv, pass its `python.exe` as the first argument.

Both `ten-controller` and `tek-controller` console entry points are installed.
If their Scripts directory is not on PATH, use `python -m tek_controller`.
`pywebview` is a Windows-only Controller dependency; Runtime providers do not
install the Windows GUI stack. `websocket-client` is installed for the remote
terminal. The terminal is an authenticated WSS client to a Bubblewrap sandbox:
only the selected notebook workspace is persistently writable, `/tmp` is private
and capped, host network access is disabled, and terminal startup fails closed
when the sandbox cannot be created. It is not SSH, a separate VM, or a full
xterm emulator. TEN V9 Final was clean-install tested in a path containing spaces.

To install from built wheels instead:

```powershell
python -m pip wheel --no-deps --no-cache-dir -w .\dist .\packages\ten-core .\packages\ten-runtime .\packages\ten-controller
python -m pip install --no-cache-dir --find-links .\dist ten-core==9.1.0 ten-runtime==9.1.0 ten-controller==9.1.0
```

## Install the Controller on Linux and macOS

Per-user install bundles are committed under `dist/platform/` together with the
built Python wheels. The Controller opens a native WebKitGTK (Linux) or
WKWebView (macOS) window; an unsupported display backend reports
`VIEWER_UNSUPPORTED` instead of falling back to a browser tab.

Linux x86_64:

```bash
bash dist/platform/linux/install.sh dist/platform/linux/packages
```

macOS Intel or Apple Silicon (builds an unsigned, unnotarized `.app`):

```bash
bash dist/platform/macos/install.sh "$HOME/Applications/TEN Controller.app" dist/platform/macos/packages
```

See `docs/install-linux.md`, `docs/install-macos.md` and
`docs/platform-compatibility.md` for display dependencies and the distinction
between tested and only-implemented host platforms.

## Start a remote runtime

For a notebook provider, set `TEN_SESSION_SECRET` to the value generated in the
Controller and run the runtime cell. The **Start VM** view generates a notebook
snippet for manual-notebook providers; TEN does not pretend a launch API exists.
For an SSH provider, use the actual SSH connection and Runtime installation
available to you.

The Runtime prints only:

```text
host = <tunnel host>
pair = <human pair code>
```

Then, in the Controller, open **Connection**, enter the host, verify the pair,
click **Fetch & Connect**, and click **Open Display**. Optional Runtime selectors
are `TEN_PROVIDER_ID`, `TEN_PROVIDER_NAME`, `TEN_TUNNEL=cloudflare|relay`, and
`TEN_EXPORT_DIR`. The legacy `TEK_*` names are still accepted.

## Window VNC

**Open Display** and **Open VNC** open a separate native Windows window, never a
browser tab. A child `python -m tek_controller.viewer_host` process hosts
WebView2. The kickoff URL is single-use and passed over stdin, not argv. The
Runtime sets the authenticated cookie and redirects to `/tek/viewer`, which
injects the derived RFB password into noVNC itself.

- Live guest display and noVNC keyboard/mouse path.
- Scale-to-fit, Fullscreen, Ctrl+Alt+Del, and Reconnect controls.
- No manual VNC password prompt.
- Closing the viewer never stops the VM; reopening uses a fresh kickoff URL.
- Closing the Controller closes the viewer, not the remote VM.

The QEMU RFB server, websockify, tunnel, cookie, Origin, and CSP protections are
preserved. OS-reserved shortcuts still belong to Windows; use the toolbar for
Ctrl+Alt+Del.

## Final security profile

- The default guest network is `network="restricted"`: QEMU uses
  `-nic user,model=virtio,restrict=on`, blocking host access and routed outbound
  traffic. Use `network="user"` explicitly for outbound networking or
  `network="none"` for no NIC.
- QEMU seccomp is requested by default with obsolete-syscall, privilege,
  spawn, and resource-control restrictions. QEMU must accept the profile; live
  Linux verification (`Seccomp: 2`) is documented in `docs/e2e-verification.md`.
- QMP and VNC remain loopback-only. Host device passthrough, shared folders,
  USB passthrough, and guest clipboard sharing are disabled. Sensitive raw QEMU
  overrides are rejected.
- The descriptor reports platform, observed isolation interfaces, and the
  requested/accepted security profile. `accepted_by_qemu` is not a penetration
  test or proof of guest isolation.
- Viewer cookies last 15 minutes. After cookie expiry, reopen the display from
  the Controller for a fresh single-use kickoff URL.

## VM operations and storage

The dashboard's **Reset VM**, **Shutdown VM**, and **Export Disk** actions use
`POST /tek/control` with the same session cookie and Origin checks as the other
protected routes. A `202 accepted` response is not shown as completion; the
Controller polls the real operation result.

QCOW2 creation, pre-existing disks, backing overlays, validation, and stopped-VM
export are implemented. Scratch storage is temporary by default. **Export is an
explicit provider-side file operation, not automatic persistence.** Restore by
validating and attaching the exported disk as `GuestConfig.disk_path`.

## Provider-independent execution

- TUEL provides `ExecutionRequest`/`ExecutionResult`, timeouts, cancellation,
  session association, output, and diagnostics.
- `ProviderRegistry` resolves adapters without provider-name branches in Core.
- `NotebookProviderAdapter` reports manual execution honestly.
- `SSHProviderAdapter` uses system `ssh` when present and quotes remote argv.
- Runtime descriptors optionally carry `ten.capabilities.v1`, including partial
  or unknown support rather than invented capabilities.

See `docs/provider-matrix.md` for actual evidence per provider.

## Security

- Session secrets are not printed, placed in URLs/argv, written to descriptors,
  or logged. Display/terminal/metrics/status/control routes require derived
  credentials or the session cookie as appropriate.
- WebSocket upgrades authenticate before `101`; Origin and `Sec-Fetch-Site` are
  checked. VNC and websockify stay on loopback.
- Remote terminal commands run only inside Bubblewrap user/mount/PID/network
  namespaces, with UID/GID 65534, no Linux capabilities, read-only system
  binaries, a private 512 MiB `/tmp`, and one writable notebook-workspace mount.
  The runtime refuses an unrestricted-shell fallback if Bubblewrap, `prlimit`,
  or the workspace is unavailable; at most two shells may run concurrently.
  This shares the provider kernel and is not a VM;
  see `docs/terminal-sandbox-security.md` for the boundary and limitations.
- The viewer page is `no-store`, `X-Frame-Options: DENY`, no-referrer, and uses
  a nonce-gated CSP. Kickoff responses are `no-store` and `no-referrer`.
- VM control accepts only `reset`, `shutdown`, and `export`, serializes
  operations, and rejects concurrent requests.
- QEMU is never auto-restarted by the watchdog. Expected shutdown is
  distinguished from a failed VM.

## Tests and evidence

```powershell
cd packages/ten-core       ; python -m pytest
cd ..\ten-runtime          ; python -m pytest
cd ..\ten-controller       ; python -m pytest
```

Current Final results and skipped-test reasons are recorded in
`docs/TEN_V9_FINAL_RELEASE_REPORT.md`. A skipped test is not a pass. For live
verification, use `docs/e2e-verification.md`. OS evidence is in
`docs/os-compatibility.md`; current limitations are in `docs/limitations.md`.

## Documentation

- `docs/architecture.md` — system and media architecture
- `docs/protocol.md` — descriptor, authentication, viewer, status, and control
- `docs/provider-matrix.md` — provider capability evidence
- `docs/os-compatibility.md` — ordered ten-tests-per-OS evidence
- `docs/e2e-verification.md` — reproducible live test procedure
- `docs/limitations.md` — blockers and unsupported behavior
- `docs/TEN_V9_FINAL_RELEASE_REPORT.md` — Final release evidence and limitations
- `docs/TEN_V9_FINAL_PHASE1_AUDIT.md` — Final audit findings register
- `docs/TEN_V9_FINAL_VNC_REPORT.md` — native viewer control evidence
- `docs/TEN_V9_FINAL_OS_STORAGE_REPORT.md` — OS/storage verification status
- `docs/v9-final-report.md` — earlier V9 engineering report (historical)

## License

MIT. See `LICENSE`.
