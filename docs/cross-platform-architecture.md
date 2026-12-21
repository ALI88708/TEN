# TEN Cross-Platform Architecture

## Two separate layers

- **Platform Abstraction Layer** (`tek_core.platform`) describes the OS running
  the Controller: platform/architecture, directories, processes, native display
  backend, file-manager integration and QEMU capability reports.
- **Provider Compatibility Layer** describes the remote Runtime: secret storage,
  capabilities, QEMU/KVM, networking and SENTRY. A Controller on macOS does not
  make the remote provider macOS, and vice versa.

## Current mappings

| Concern | Windows | Linux | macOS |
|---|---|---|---|
| Config | `%APPDATA%/TEN` | `$XDG_CONFIG_HOME` or `~/.config/TEN` | `~/Library/Application Support/TEN` |
| Documents | Shell Folders | XDG user dirs or `~/Documents` | `~/Documents` |
| Native display | WebView2 (`edgechromium`) | GTK/WebKitGTK (`gtk`) | WKWebView (`cocoa`) |
| File manager | `os.startfile` | `xdg-open` | `open` |
| Secret storage | DPAPI | owner-only file permissions | owner-only file permissions; Keychain not implemented |
| QEMU probe | binary/architecture, no KVM assumption | `/dev/kvm` or TCG | binary/architecture, no Linux KVM assumption |

The viewer never silently falls back to a browser tab. Missing backend packages
produce `VIEWER_UNSUPPORTED` with the dependency named. `viewer_capabilities()`
never sets `verified=True` from detection alone.

## Runtime boundaries

QEMU/KVM, TAP/nftables/dnsmasq, `/proc` metrics and SENTRY remain Runtime-side
capabilities. Non-Linux SENTRY reports Unsupported. TCG is a capability fallback,
not a promise of equal performance or architecture support. Apple Silicon
requires a separate guest-architecture/emulation review.

## Secret and network boundaries

Existing API-key signing, cookie/Origin checks, replay protection and Cloudflare
transport are unchanged. Platform code cannot relax them. Tunnel logs use a
portable temp path. No secret is placed in platform-detection logs.
