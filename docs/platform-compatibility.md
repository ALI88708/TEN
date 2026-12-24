# Platform Compatibility Matrix

`Verified` means executed on a real available host. `Partial` means implemented
but not fully validated on that platform. `Unsupported` means no safe
implementation is claimed.

| Component | Windows 10/11 x64 | Linux x86_64 | macOS Intel | macOS Apple Silicon |
|---|---|---|---|---|
| Controller | **Verified** on Windows 10 | Partial; CI green 2026-12-21, physical host pending | Partial; CI green 2026-12-21, physical host pending | Partial; CI green 2026-12-21, physical host pending |
| Native Guest Display | **Verified** WebView2 smoke | Partial: GTK backend, no real window tested here | Partial: Cocoa backend | Partial: Cocoa backend |
| QEMU integration | Partial: controller only; runtime remote | Partial: runtime probe, real guest pending | Partial: architecture probe only | Partial: aarch64 probe only |
| Network/AuthProxy | Verified local tests | Partial: no live provider here | Partial: no live provider here | Partial: no live provider here |
| ISO Manager | Verified local tests | Partial | Partial | Partial |
| QCOW2 Manager | Verified local tests | Partial | Partial | Partial |
| Snapshots | Verified local tests | Partial | Partial | Partial |
| API Key Manager | **Verified incl. real DPAPI** | Partial: file permissions | Partial: file permissions, no Keychain | Partial: file permissions, no Keychain |
| Plugins | Verified local tests | Partial | Partial | Partial |
| SENTRY | N/A Controller-side | Partial: Linux Runtime only; real kernel test pending | **Unsupported** | **Unsupported** |
| TEN MESH | Locally validated prototype (security review 2026-12-24: `docs/mesh-security-review.md`) | Same prototype | Same prototype | Same prototype |
| Windows ARM64 | **Unverified** | — | — | — |

BSD is out of scope.

## CI evidence (separate from physical-host evidence)

- Workflow `.github/workflows/cross-platform.yml`, run
  https://github.com/ALI88708/TEN/actions/runs/50830020768 (run ID
  `50830020768`), commit `9d9ac6e9844c68e4c7023c13df3bec53ec7460fa`,
  executed 2026-12-21: all four jobs (Windows x64, Linux x86_64, macOS
  Intel, macOS Apple Silicon) succeeded with Core/Controller/Runtime/MESH
  tests and platform bundle builds on Python 3.14.
- That run emitted the Controller warning
  `RuntimeError: main thread is not in main loop`; it was root-caused and
  fixed on the gap-assessment branch (`tek_controller/uimarshal.py`,
  commit `d71194c`) with a CI tripwire and regression tests — see
  `docs/testing-status.md`.
- Gap-assessment branch run
  https://github.com/ALI88708/TEN/actions/runs/51574974238 (run ID
  `51574974238`), commit `1fca698`, executed 2026-12-24: all seven jobs
  green — the 4-OS matrix on Python 3.14 plus the new `python-compat` job
  (Python 3.11/3.12/3.13, Linux). One first-attempt Windows "Runtime
  tests" failure had no corresponding code change and passed on rerun; it
  is recorded as an apparent runner flake in `docs/testing-status.md`,
  not as a fixed defect.
- CI success is evidence of automated-suite execution on hosted runners
  only. It does **not** move any row above to `Verified`: `Verified` still
  means executed on a real available host, and physical-host verification
  remains outstanding exactly as the matrix notes say.
