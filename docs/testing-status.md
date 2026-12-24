# Testing status

Last updated: 2026-12-24 (TEN V9.1.0 independent gap assessment, branch
`arena/9bd74c81-ten`).

This document separates three evidence classes and never mixes them:

1. **CI verification** — automated suites executed by GitHub Actions.
2. **Local verification** — suites executed in the audit sandbox.
3. **Physical-host verification** — real OS, display, guest, and provider
   execution.

A green CI run is not a physical-host verification, and neither is a build.
Historical reports (`docs/TEN_V9_*.md`, `docs/v9-final-report.md`, and other
dated release documents) are preserved as written for their execution dates;
they are not rewritten here.

## 1. CI verification (automated)

Workflow: `.github/workflows/cross-platform.yml` (`cross-platform-tests`).

| Field | Value |
|---|---|
| Run URL | https://github.com/ALI88708/TEN/actions/runs/50830020768 |
| Run ID | `50830020768` |
| Commit | `9d9ac6e9844c68e4c7023c13df3bec53ec7460fa` |
| Date | 2026-12-21 |
| Result | success — all 4 jobs green |

Each job runs Core, Controller, Runtime, and MESH tests, then builds the
platform bundle:

| Job | Runner | Python | Display | Duration | Result |
|---|---|---|---|---:|---|
| Windows x64 | `windows-latest` | 3.14 | native | 3m54s | success |
| Linux x86_64 | `ubuntu-24.04` | 3.14 | Xvfb | 3m37s | success |
| macOS Intel | `macos-15-intel` | 3.14 | native | 8m8s | success |
| macOS Apple Silicon | `macos-15` | 3.14 | native | 5m30s | success |

Artifacts uploaded: `ten-Windows x64-bundle`, `ten-Linux x86_64-bundle`,
`ten-macOS Intel-bundle`, `ten-macOS Apple Silicon-bundle`.

### Warnings recorded from that run (not hidden)

- Controller tests emitted `RuntimeError: main thread is not in main loop`.
  Root cause: worker threads called `root.after()` directly; CPython's
  `_tkinter.WaitForMainloop()` polls up to 1 s for the `dispatching` flag
  (set only while `mainloop()`) and then raises, so any worker finishing
  outside a running mainloop died with that error while pytest still passed.
  Fixed on this branch by `tek_controller/uimarshal.py`
  (`UiMarshaler` queue + main-thread ticker; commit `d71194c`) with:
  - `tests/conftest.py` — session tripwire that fails the test (and the
    session for between-test emissions) naming the thread, chaining to the
    default `threading.excepthook` so nothing is suppressed;
  - `tests/test_uimarshal.py` — headless contract tests;
  - `tests/test_ui_thread_safety.py` — real-Tk tests reproducing the CI
    lifecycle without ever entering `mainloop()`.
  The original run's job logs are auth-gated and could not be re-downloaded
  during this audit, so the exact originating test will be named by the
  tripwire on the next CI run.
- GitHub annotation: macOS arm64 runner capacity may cause queue delays.
- Skipped-test counts for that run are not recoverable from run metadata;
  the skip classes of the same suites are listed under local verification.

## 2. Python compatibility — official supported range: 3.11–3.14

| Package | Declared `requires-python` | Evidence |
|---|---|---|
| ten-core | `>=3.11` | corrected from `>=3.10`: uses `enum.StrEnum` (3.11+) |
| ten-runtime | `>=3.11` | corrected from `>=3.10`: uses `enum.StrEnum`, `datetime.UTC` |
| ten-controller | `>=3.11` | unchanged |
| ten-mesh | `>=3.11` | unchanged |

- Declared minimum: **3.11** (matches `README.md` and
  `docs/runtime-bootstrap-design.md`; no 3.12+ APIs exist in the packages).
- CI coverage: the existing 4-OS matrix runs Python **3.14** (unchanged
  successful matrix); the `python-compat` job added 2026-12-24 on this
  branch runs **3.11, 3.12, and 3.13** on Linux x86_64 with the full
  Core/Controller/Runtime/MESH suites. Its first run is pending.
- Minimum-version evidence: the audit sandbox runs Python 3.11.2 and the
  full local suites pass on it (section below).

## 3. Local verification (audit sandbox, 2026-12-24)

Sandbox: Debian 12, Python 3.11.2, no display, no `tkinter`, no KVM, no QEMU,
no `CAP_NET_ADMIN`.

| Suite | Passed | Failed | Skipped |
|---|---:|---:|---:|
| ten-controller | 280 | 0 | 15 |
| ten-core | 36 | 0 | 3 |
| ten-runtime | 595 | 0 | 28 |
| ten-mesh | 43 | 0 | 0 |

Skip reasons (local):

- Controller: 12 skips — modules guarded by `pytest.importorskip("tkinter")`
  (including the new `test_ui_thread_safety.py`); 3 skips — real Windows
  DPAPI tests. CI executes the Tk suites on runners that have a display.
- Core: 3 skips — Windows process-tree semantics.
- Runtime: SENTRY real-kernel test (`TEN_SENTRY_REAL_TESTS=1` +
  `CAP_NET_ADMIN`), QEMU/e2e tests (`qemu-system-x86_64` + `websockify`
  absent), real Cloudflare tunnel NOT_RUN, and other platform-gated cases.

## 4. Physical-host verification — not established

Still required before any platform moves to Verified:

- Real Linux desktop and WebKitGTK window.
- Real macOS Intel and Apple Silicon installation and native window.
- macOS Keychain and signing/notarization decisions.
- Windows 11 verification; Windows ARM64 status decision.
- Distribution-specific Linux installation tests (Fedora, Arch, Mint).
- Real Linux QEMU guests (Linux + Windows), real SENTRY kernel behavior,
  real provider bootstrap.

`docs/platform-compatibility.md` records CI evidence and physical-host
evidence separately; a successful build or CI run alone never changes a
platform to Verified.
