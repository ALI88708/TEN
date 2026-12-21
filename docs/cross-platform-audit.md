# TEN Cross-Platform Audit (2026-12-14)

## Windows-only implementation points

- `tek_controller/viewer_host.py`: hardcoded `gui="edgechromium"`; the docstring
  describes a Win32 window.
- `tek_controller/app.py`: non-Windows opens a browser tab instead of a native
  guest window, so the current display is not cross-platform native.
- `tek_controller/qcow2.py`: Windows Shell Folders registry lookup; other
  platforms fall back to `~/Documents` without an XDG/macOS adapter.
- `tek_controller/settings.py`, `guests.py`: APPDATA vs generic `~/.config`
  rather than a single platform directory policy.
- `secret_protection.py`: real current-user DPAPI, correctly isolated. No
  equivalent Keychain/Linux secret backend is implemented.
- `theme.py`, `clipboard.py`: Windows/ctypes integration, isolated from core.
- `export_bridge.py`: per-OS file-manager commands should use one adapter.
- Process creation uses `CREATE_NO_WINDOW` only on Windows and is otherwise
  mostly portable.

## Linux-specific implementation points

- Runtime QEMU/KVM, `/dev`, `/proc`, `/sys`, cgroups, VFIO, TAP/nftables/dnsmasq
  and SENTRY are Linux-specific. Capability detection is required and is not a
  reason to run those commands on macOS or Windows.
- Runtime dependency installation assumes Debian/Ubuntu `apt-get`; Fedora, Arch
  and Mint are not equivalently verified.
- Metrics read `/proc`; they are not portable to macOS and must report
  unavailable rather than fake host data.
- Several default storage paths preferred provider-specific directories then `/tmp`; provider paths
  must remain provider-specific, not be treated as universal Linux paths.

## macOS-specific findings

- No macOS Platform Adapter, Application Support policy, Keychain backend,
  `.app`/`.dmg` packaging, Apple Silicon capability report, or notarization
  workflow exists.
- QEMU currently targets `qemu-system-x86_64` and Linux runtime assumptions.
  Apple Silicon and Intel are not verified and must not be presented as
  equivalent virtualization targets.
- Linux TAP/nftables/KVM do not exist on macOS. SENTRY must remain Unsupported
  there, not silently substitute a weaker firewall.

## Network and lifecycle findings

- Native display is Windows-only; the non-Windows browser fallback violates the
  native-window requirement.
- `tek_runtime/tunnel.py` hardcodes `/tmp/tek-cloudflared.log`, which should be a
  portable temp path.
- Accepted platform differences need explicit Unsupported states rather than
  silently using slirp unrestricted networking or faking metrics.
- Existing AuthProxy signing, cookie/Origin checks and replay protection should
  remain unchanged during platform work.

## Packaging and verification gaps

- No reproducible per-platform installer scripts or CI matrix exists.
- Windows is the only available development/test host. Linux and macOS tests are
  NOT RUN locally and require CI or physical hosts before being marked Verified.
- There is no Windows ARM64 evidence; it will remain unverified unless a host is
  available.
