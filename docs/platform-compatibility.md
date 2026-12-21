# Platform Compatibility Matrix

`Verified` means executed on a real available host. `Partial` means implemented
but not fully validated on that platform. `Unsupported` means no safe
implementation is claimed.

| Component | Windows 10/11 x64 | Linux x86_64 | macOS Intel | macOS Apple Silicon |
|---|---|---|---|---|
| Controller | **Verified** on Windows 10 | Partial; CI prepared | Partial; CI prepared | Partial; CI prepared |
| Native Guest Display | **Verified** WebView2 smoke | Partial: GTK backend, no real window tested here | Partial: Cocoa backend | Partial: Cocoa backend |
| QEMU integration | Partial: controller only; runtime remote | Partial: runtime probe, real guest pending | Partial: architecture probe only | Partial: aarch64 probe only |
| Network/AuthProxy | Verified local tests | Partial: no live provider here | Partial: no live provider here | Partial: no live provider here |
| ISO Manager | Verified local tests | Partial | Partial | Partial |
| QCOW2 Manager | Verified local tests | Partial | Partial | Partial |
| Snapshots | Verified local tests | Partial | Partial | Partial |
| API Key Manager | **Verified incl. real DPAPI** | Partial: file permissions | Partial: file permissions, no Keychain | Partial: file permissions, no Keychain |
| Plugins | Verified local tests | Partial | Partial | Partial |
| SENTRY | N/A Controller-side | Partial: Linux Runtime only; real kernel test pending | **Unsupported** | **Unsupported** |
| TEN MESH | Locally validated prototype | Same prototype | Same prototype | Same prototype |
| Windows ARM64 | **Unverified** | — | — | — |

BSD is out of scope. A CI run is not claimed by this document; `.github/workflows/
cross-platform.yml` is prepared for Windows, Ubuntu, macOS Intel and Apple Silicon.
