# TEN V9 Final — Cross-Platform Engineering & Network Reliability Report

> **Status note (2026-12-24):** Sections 1–14 are preserved as written for
> their original execution date (local runs only; CI was "prepared", not
> executed, at that time). The CI execution that later occurred — including
> the Controller threading warning and its fix — is recorded in the dated
> addendum at the end of this document and in `docs/testing-status.md`.

## 1. Summary of changes

- Added `tek_core.platform`, a Controller-side Platform Abstraction Layer for
  platform/architecture identity, directories, processes, native display and
  QEMU capability reports.
- Replaced the non-Windows browser-tab fallback with native display backends:
  WebView2, GTK/WebKitGTK and WKWebView. Missing backends fail explicitly with
  `VIEWER_UNSUPPORTED`; no browser fallback is used.
- Unified configuration/Documents/process/file-manager behavior while retaining
  existing lowercase Linux settings paths for compatibility.
- Made the Cloudflare tunnel log path portable.
- Added reproducible per-user installation bundles for Windows/Linux/macOS and a
  CI matrix. No public release, tag or push was performed.

## 2. New architecture

Controller Platform Layer and Provider Compatibility Layer are separate. The
first describes the local OS; the second describes the remote Runtime. Runtime
QEMU/KVM, SENTRY and provider networking are not copied onto incompatible hosts.

## 3. Supported systems and architectures

- **Verified on the available host:** Windows 10 x64.
- **Implemented but not fully verified here:** Windows 11 x64, Linux x86_64,
  macOS Intel, macOS Apple Silicon.
- **Unverified:** Windows ARM64.
- **Out of scope:** BSD.

These are implementation statuses, not blanket support claims.

## 4. Component matrix

| Component | Windows | Linux | macOS |
|---|---|---|---|
| Controller | **Verified** on Windows 10 | Partial; implementation + CI prepared | Partial; implementation + CI prepared |
| Guest Display | **Verified** WebView2 smoke | Partial: GTK backend, not opened on a real Linux desktop | Partial: Cocoa backend, not opened on macOS |
| QEMU Integration | Partial: Controller side; remote Runtime | Partial: capability probe, simulated tests, real guest pending | Partial: architecture probe only |
| Network | Verified local AuthProxy/transport tests | Partial: no live provider test here | Partial: no live provider test here |
| ISO Manager | Verified local tests | Partial | Partial |
| QCOW2 Manager | Verified local tests | Partial | Partial |
| Snapshots | Verified local tests | Partial | Partial |
| API Key Manager | **Verified incl. real DPAPI** | Partial: owner-only file permissions | Partial: owner-only permissions, no Keychain |
| Plugins | Verified local tests | Partial | Partial |
| SENTRY | N/A Controller-side | Partial: Linux Runtime, real kernel test pending | **Unsupported** |
| TEN MESH | Locally validated prototype | Same prototype | Same prototype |
| Installer | Verified PowerShell parse + bundle build | Partial: `bash -n`, no real distro install | Partial: `bash -n`, unsigned app build not run here |

## 5. Windows implementation

- Existing Controller, VNC, terminal, ISO/QCOW2/snapshot/plugin and API-key
  behavior was retained and retested.
- Native display remains WebView2. DPAPI remains the vault protector.
- Shell Folders and per-user install under `%LOCALAPPDATA%/TEN`; no admin needed.
- Windows 10 is verified. Windows 11 uses the same supported APIs but was not
  independently executed. Windows ARM64 is unverified.

## 6. Linux implementation

- Config uses XDG; Documents supports `user-dirs.dirs` with fallback.
- Native display selects GTK/WebKitGTK and reports missing GI/WebKit dependencies.
- Installer is per-user and prints distribution-specific dependency hints for
  Debian/Ubuntu/Mint, Fedora and Arch. No systemd assumption is made.
- KVM/TAP/nftables/dnsmasq/SENTRY remain capability-gated. No real Linux desktop
  or SENTRY kernel test was available.

## 7. macOS implementation

- Config uses `~/Library/Application Support/TEN`; native display selects Cocoa
  (WKWebView).
- Installer builds an unsigned `.app` on the target Mac, with architecture-aware
  QEMU probing (`aarch64` on Apple Silicon).
- No code-signing/notarization claim, no Keychain implementation, and no claim of
  Intel/Apple Silicon performance or virtualization parity.
- Linux SENTRY is explicitly Unsupported on macOS.

## 8. Network issues found, causes and fixes

| Issue | Cause | Fix |
|---|---|---|
| Non-Windows display opened a browser tab | WebView2 GUI hardcoded to Windows | Platform backend selection and no-tab policy |
| Missing display dependency could be hidden | No capability/error contract | `VIEWER_UNSUPPORTED` with the dependency named |
| Tunnel log assumed `/tmp` | Hardcoded Unix path | Portable system temp path, optional `TEN_TUNNEL_LOG` |
| Config/Documents policy fragmented | Windows-only and generic fallback assumptions | Central platform adapter, preserving legacy settings paths |
| Platform capability could look like verification | Probe results are not execution evidence | `verified=False` in display/QEMU probes |

No defect in request signing, cookie/Origin validation or Cloudflare protocol was
found or changed. No API key/session secret was added to URLs or logs.

## 9. Executed verification

| Suite | Passed | Failed | Skipped |
|---|---:|---:|---:|
| ten-core | 32 | 0 | 2 |
| ten-runtime | 525 | 0 | 41 |
| ten-controller | 334 | 0 | 2 |
| ten-mesh | 43 | 0 | 0 |
| notebook release | 5 | 0 | 0 |
| Controller smoke | `smoke ok` | — | — |

Additional executed checks:
- PowerShell installer parse: OK.
- Linux/macOS shell `bash -n`: OK.
- `tools/build_platform_packages.py`: all three bundles built.
- MESH multi-process and local real-TCP tests included above.

## 10. Not executed

- Real Linux desktop/X11/Wayland native display or distribution installation.
- Real macOS Intel/Apple Silicon application, Keychain, Gatekeeper or notarization.
- Windows 11 physical host or Windows ARM64.
- Real provider/tunnel, real Linux QEMU guest, or real SENTRY kernel verification.
- CI execution itself; `.github/workflows/cross-platform.yml` is only prepared.

## 11. New dependencies and build files

No new runtime dependency was added. Existing `pywebview`, `cryptography`,
`psutil` and `pytest` are used by tests/packaging; no commercial service is
required.

New files:
- `packages/ten-core/tek_core/platform.py`
- `packaging/windows/install.ps1`
- `packaging/linux/install.sh`
- `packaging/macos/install.sh`
- `tools/build_platform_packages.py`
- `.github/workflows/cross-platform.yml`

Modified Controller settings, QCOW2 paths, guest catalog, export folder opening,
native viewer host and app display flow; Runtime tunnel log path. New audit,
architecture, install, compatibility, QEMU and troubleshooting documentation.

## 12. Known limitations

- Linux/macOS/Windows 11/ARM64 are not physically verified here.
- Keychain is not implemented; POSIX vaults rely on owner-only permissions.
- macOS app is unsigned and unnotarized; no `.dmg`, `.exe` or AppImage is claimed.
- Apple Silicon guest emulation and performance remain unverified.
- SENTRY remains Linux-only and real-kernel-unverified.
- MESH stays a locally validated prototype, not the production transport.

## 13. Remaining risks

Backend availability alone does not prove a usable native window. Remote QEMU
and provider networking can differ by privileges and architecture. Distribution
metadata and installation scripts need real-host validation before a general
release.

## 14. Steps before Arena.ai review

1. Run the CI matrix and attach per-platform results; do not hide a failing OS.
2. Verify real Linux and macOS Controller windows, VNC, keyboard, mouse, resize,
   reconnect and close behavior on physical hosts.
3. Verify a real Runtime/tunnel connection and at least one guest boot per
   architecture class, including an Apple Silicon guest decision.
4. Execute real Linux SENTRY isolation tests and distribution-specific installs.
5. Decide and implement macOS Keychain policy; sign/notarize distribution builds
   if required, then validate installation/uninstallation.
6. Only then reassess production readiness; do not promote MESH automatically.

## 15. Addendum (2026-12-24): CI execution evidence

Sections 9 and 10 above state that CI had not been executed; that was true
when this report was written and is kept for history. The subsequent CI
evidence is:

| Field | Value |
|---|---|
| Workflow | `.github/workflows/cross-platform.yml` (`cross-platform-tests`) |
| Run | https://github.com/ALI88708/TEN/actions/runs/50830020768 (ID `50830020768`) |
| Commit | `9d9ac6e9844c68e4c7023c13df3bec53ec7460fa` |
| Date | 2026-12-21 |
| Result | success on Windows x64, Linux x86_64, macOS Intel, macOS Apple Silicon — Core/Controller/Runtime/MESH tests plus platform bundle builds, Python 3.14 |
| Artifacts | `ten-<platform>-bundle` for all four platforms |

Recorded warnings and follow-up (not hidden):

- Controller tests emitted `RuntimeError: main thread is not in main loop`
  (worker threads calling `root.after()` outside a running `mainloop()`).
  Root-caused to CPython `_tkinter.WaitForMainloop` and fixed on the
  gap-assessment branch by `tek_controller/uimarshal.py` (commit `d71194c`)
  with a CI tripwire (`tests/conftest.py`) that fails the run naming the
  offending test/thread, plus headless (`tests/test_uimarshal.py`) and
  real-Tk (`tests/test_ui_thread_safety.py`) regression tests.
- GitHub annotation: macOS arm64 runner capacity may cause queue delays.

Scope limits of this evidence: CI green does not change any status in
section 4 to Verified, does not cover physical-host behavior (sections 10
and 12 remain in force), and does not execute real QEMU guests, real
SENTRY kernel tests, or provider bootstraps. See `docs/testing-status.md`
for the three-way separation of CI, local, and physical-host evidence.
