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

### First verification run of the fixes on this branch (2026-12-24)

| Field | Value |
|---|---|
| Run URL | https://github.com/ALI88708/TEN/actions/runs/51574974238 |
| Run ID | `51574974238` |
| Commit | `1fca698` (steps 1–3: threading fix, docs, Python matrix) |
| Result | **success — all 7 jobs green** |

Job detail: the 4-OS matrix (Windows x64, Linux x86_64, macOS Intel,
macOS Apple Silicon — Python 3.14) plus the new `python-compat` job
(Python 3.11/3.12/3.13 on Linux). The first attempt of this run had one
failure — Windows x64, step "Runtime tests" — with no runtime code changed
on the branch and all six other jobs green; GitHub job logs for that attempt
are auth-gated and were not retrievable. The failed job was re-run and
passed, giving the final all-green result above. This is recorded as an
apparent runner flake, not as a fixed defect; the session tripwire
(section 1) will attribute any recurrence to a named test.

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
  Core/Controller/Runtime/MESH suites; run `51574974238` was green on all
  three (and on the 4-OS matrix) — see section 1.
- Minimum-version evidence: the audit sandbox runs Python 3.11.2 and the
  full local suites pass on it (section below).

## 3. Local verification (audit sandbox, 2026-12-24)

Sandbox: Debian 12, Python 3.11.2, no display, no `tkinter`, no KVM, no
`CAP_NET_ADMIN`. QEMU was not preinstalled; a source-built QEMU 8.2.0 was
added later the same day and is covered separately in section 5 (counts in
section 3 are the pre-QEMU baseline, kept as recorded).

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

## 5. Real QEMU and Linux guest verification (audit sandbox, 2026-12-24)

This section records **real-execution evidence** obtained inside the audit
sandbox (Debian 12 container, 2 cores, no `/dev/kvm`). It upgrades the QEMU
and QCOW2 rows from "skipped — binary absent" to executed evidence, and it
does **not** touch physical-host, Windows-guest, KVM, or SENTRY status, which
remain as stated in section 4.

### 5.1 Toolchain actually built and run (not mocks)

All components were compiled from source in the sandbox because no package
manager and no release-asset downloads are available there:

| Component | Version | Source | Notes |
|---|---|---|---|
| QEMU (system + img) | 8.2.0 | `qemu/qemu` tag `v8.2.0` | `x86_64-softmmu`, TCG, VNC (nettle/DES password), slirp 4.8 `-nic user`, seccomp `-sandbox`, qcow2, QMP |
| Linux kernel | 6.6.0 | `torvalds/linux` tag `v6.6` | config generated with `kconfiglib` (sandbox has no flex/bison), `tinyconfig`-derived fragment, serial console + initramfs |
| libfdt | 1.6.0 | `islet-project/assets` vendored dtc (library only) | qemu `fdt=system` |
| glib / pixman / pcre2 / zlib / libffi / pkgconf | 2.74.3 / 0.46.4 / 10.50 / 1.3.1 / 3.2 / 3.0.11 | upstream sources | qemu build deps |
| libslirp | 4.8.0 | `mirror/vbox` vendored tree | TEN `network="restricted"` path (`-nic user,...,restrict=on`) |
| nettle headers | 3.8.1 | `gnutls/nettle` tag `nettle_3.8.1_release_20220727` | VNC `set_password` needs DES-ECB |
| bubblewrap | 0.13.2 | `containers/bubblewrap` | TEN terminal sandbox (`bwrap`) |
| busybox (guest) | 1.35.0 static | npm `busybox-static` | guest userland in initramfs |

### 5.2 Real guest boot evidence

Command: `qemu-system-x86_64 -machine pc -m 256M -kernel bzImage -initrd
initramfs.cpio.gz -append "console=ttyS0" -serial stdio -no-reboot` (TCG).

Raw console log: `docs/evidence/qemu-tcg-guest-boot-2026-12-24.log`.

Observed in that log, in order: kernel decompression, `Linux version 6.6.0`,
e820/ACPI/TSC bring-up, `Run /init as init process`, then the guest-side
markers `TEN-GUEST-BOOT-OK`, `TEN-GUEST-UID`, `TEN-GUEST-BUSYBOX-OK`,
`TEN-GUEST-POWEROFF`, and `reboot: Restarting system`. QEMU then exited with
status 0 (`-no-reboot`). This is a real kernel booting real guest userspace
over emulated serial — not a mock.

### 5.3 TEN suites executed against that real QEMU (2026-12-24)

| Suite | Result | Notes |
|---|---|---|
| `packages/ten-runtime/tests/test_qemu_real.py` | **9 passed, 1 skipped** | skip = OVMF/UEFI not present in sandbox |
| `packages/ten-runtime/tests/test_e2e_local.py` | **10 passed, 0 failed** | real QEMU + websockify + AuthProxy + bwrap terminal |
| full `packages/ten-runtime` | **616 passed, 7 skipped** | baseline without QEMU was 595 passed / 28 skipped; the +21 are QEMU-gated tests that now genuinely execute |
| full `packages/ten-controller` (step 1 evidence) | 280 passed, 15 skipped | Tk tests skip headless; run under Xvfb in CI |
| `packages/ten-core`, `packages/ten-mesh` | 36/3, 43/0 | unchanged |

QEMU-gated tests now exercised for real include: start/monitor/QMP/VNC-RFB
handshake with VNC password (`set_password` over DES), port-5900 fallback,
orphan-QEMU refusal, qcow2 disk boot (`qemu-img create` + attach), Q35
machine start, private QMP socket directory, metrics while running, and the
end-to-end session path (`TEN READY` → pairing → terminal command inside a
bubblewrap sandbox).

### 5.4 QCOW2 transfers and snapshots (step 6 scope)

- **Real**: `tek_runtime/disk.py` shells out to `qemu-img create/check/info/
  convert`; the suites above ran those paths against qemu-img **8.2.0**
  (disk create+boot, `qemu-img check` validation, invalid-image rejection,
  export convert).
- **Not real yet**: `tests/test_snapshots.py` and `tests/test_snapshot_*.py`
  drive `SnapshotManager` with a `FakeQemuImg` runner and byte-fixture
  disks. Save/restore of snapshots **on a running real guest** is therefore
  still PENDING and is not claimed here.

### 5.5 Explicit non-claims (unchanged from section 4)

- **KVM / physical host**: not available (`/dev/kvm` absent, `CapEff=0`);
  everything above ran under **TCG**. CI green or TCG boot never changes a
  platform to Verified.
- **Windows guest**: no reachable ISO in this sandbox — not booted.
- **SENTRY (step 5)**: not attempted; needs `CAP_NET_ADMIN`, nftables,
  dnsmasq — absent here. Simulated `TEN_SENTRY_REAL_TESTS` results are not
  treated as verification.
- **UEFI/OVMF**: not present; the single skipped `test_qemu_real` case is
  the UEFI boot test.
- VNC evidence is the RFB handshake + password path used by TEN, not a
  full interactive desktop session.

### 5.6 Reproduction requirements used in this sandbox

`qemu-system-x86_64`, `qemu-img`, `websockify`, `bwrap` on `PATH`;
`TEN_TERMINAL_WORKSPACE` set to a narrow writable directory; Python 3.11 with
`pytest`, `pytest-timeout`, `websocket-client`, `cryptography`, `psutil`.

## 6. First real provider adapter — OCI (step 7, 2026-12-24)

What was added (Core untouched; `tek_*` imports and the adapter contract
preserved):

- `packages/ten-core/tek_core/providers/oci.py` — `OCIProviderAdapter`
  wrapping the **official Oracle Cloud `oci` CLI** as the real local
  client, mirroring the existing SSH adapter discipline: no invented API,
  credential, tenancy, or resource; profile passed via `OCI_CLI_PROFILE`
  environment (argv cannot override it); capability observations stay
  `unknown` until a real tenancy probe runs.
- Exported from `tek_core.providers` and registrable via
  `ProviderRegistry` without any Core change.

Evidence:

| Suite | Result |
|---|---|
| `packages/ten-core/tests/test_providers.py` | **15 passed** (7 new OCI tests: unavailable path, honest-unknown inspection, argv/env translation, profile option-injection guard, registry wiring, real-CLI execution) |
| full `packages/ten-core` | **44 passed, 3 skipped** |
| `test_oci_real_cli_help_executes_when_installed` | ran the actually installed `oci` **3.99.1** binary through a real `Tuel` — `COMPLETED`, exit code 0 (skipped automatically in CI, where the CLI is not installed) |

Explicit non-claims: **no live OCI tenancy API call was made** — the sandbox
has no OCI credentials. This adapter is contract-complete and locally
executed against the real CLI; it is **not** recorded as a verified OCI
provider. Live-tenancy `inspect()`/`execute()` verification is PENDING on a
credentialed host, consistent with the rule that a provider name in code or
docs never equals provider support.

## 7. MESH security review (step 9 gate)

- The V9.1.0 plan sequences MESH work as "separately after security
  review". The review was executed 2026-12-24 over the full `ten_mesh`
  package and is documented in `docs/mesh-security-review.md`
  (evidence: `packages/ten-mesh` suite 44 passed on Python 3.11.2,
  including the new revocation/trust regression for endpoint E2E
  handshakes).
- One gap was found and fixed (endpoint E2E handshake now uses
  `require_unrevoked`); residual risks and promotion gates are listed in
  the review. **MESH remains a prototype and carries no production
  traffic; AuthProxy/Cloudflare/FRP remain the default transport.** No
  MESH production-readiness claim is made.

### CI record: gap-assessment branch final state (2026-12-24)

- Final tip run https://github.com/ALI88708/TEN/actions/runs/51620265973
  (run ID `51620265973`, commit `5e1cafb`, rerun attempt 2):
  **all seven jobs green** — Windows x64, Linux x86_64, macOS Intel,
  macOS Apple Silicon (4-OS matrix on Python 3.14) and Python
  3.11/3.12/3.13 Linux. The preceding run `51609471320` (commit
  `1c2e584`, attempt 3) was likewise all-green and is where the Windows
  fix first validated.
- The Windows "Core tests" job failed on three intermediate runs
  (`51600557454`, `51601291738`, `51602457528`) with a real test defect:
  an assertion compared `str(Path(...))` against the POSIX literal
  `"/home/audit/.oci"`, which is backslash-native on Windows. Fixed in
  `1c2e584` by comparing as paths; the suite also passes locally with the
  `oci` CLI absent (53 passed / 4 skipped) and present (54 / 3).
- macOS Apple Silicon was cancelled twice by runner infrastructure before
  executing any step (attempt 1 both mac jobs; attempt 2 Apple Silicon),
  while macOS Intel, all Linux jobs and Windows succeeded. Attempt 3 ran
  Apple Silicon green. Cancellations carried no failing step and are
  recorded as runner-infrastructure events, not test results.

- Two further local-environment fixes landed after `1c2e584`, each
  verified locally in both modes and green in run `51620265973`:
  `40d1bc7` (real-OCI-CLI evidence test skips instead of failing when no
  genuine CLI is usable) and `5e1cafb` (QCOW2 library listing test made
  hermetic to `qemu-img` presence — 280/15 controller green with
  qemu-img on PATH, 13/13 without).
