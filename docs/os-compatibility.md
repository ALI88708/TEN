# TEN V9 OS Compatibility Evidence

The order below is mandatory. **Not run** is not a pass. **Blocked** means the
required external provider/QEMU/websockify environment was unavailable on the
Windows development machine. Historical notes are not current verification.

| # | OS | Boot | Display | Keyboard | Mouse | Storage | Network | Restart | Shutdown | Persistence | Export |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Alpine Linux 3.25 | Prior user-verified login; post-change rerun NOT VERIFIED | Prior user-verified native Connected; rerun NOT VERIFIED | Prior user-verified input; rerun NOT VERIFIED | NOT VERIFIED | Automated-tested atomic lifecycle; real QCOW2 NOT VERIFIED | NOT VERIFIED; default profile is restricted | Automated-tested QMP reset; live guest NOT VERIFIED | Automated-tested honest escalation; live guest NOT VERIFIED | Temporary-only documented; restore NOT VERIFIED | Automated-tested atomic export; real file NOT VERIFIED |
| 2 | Ubuntu Server | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 3 | Arch Linux | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 4 | Ubuntu Desktop | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 5 | Linux Mint | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 6 | Fedora | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 7 | Windows 7 | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 8 | Windows 8.1 | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 9 | Windows 10 | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |
| 10 | Windows 11 | Not run: requirements are validated, not boot-proven | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run | Not run |

## Static requirement coverage (automated-tested)

- Every ISO architecture other than `x86_64` is rejected before QEMU starts.
- Windows 11 requires at least 4096 MB RAM, 64 GB disk, UEFI, q35, TPM 2.0,
  Secure Boot, and valid Secure Boot OVMF firmware.
- TPM startup uses a managed `swtpm socket --tpm2` process with private state
  and a Unix control socket. Missing `swtpm` is an actionable capability error.
- These tests validate configuration and process arguments, **not** Windows 11
  installation, activation, drivers, display, or general compatibility.

Use `docs/e2e-verification.md` to execute and record each cell. Do not advance
to the next OS until the current row has evidence or an explicit blocker.
