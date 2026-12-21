# TEN V9 Real End-to-End Verification Procedure

Run this only on a provider you are authorized to use. TEN does not bypass
provider restrictions. A real provider, Python, QEMU, websockify, and an allowed
tunnel mechanism are required. KVM is optional; TCG is supported but slower.

## 1. Install on Windows 10 Pro

From the source checkout:

```powershell
python -m pip install --no-cache-dir -e .\packages\ten-core -e .\packages\ten-controller
python -m tek_controller --version
python -m tek_controller --smoke
```

`pywebview` is installed only on Windows. Microsoft Edge WebView2 Runtime is
also required. If the console-script directory is not on PATH, use
`python -m tek_controller` and `python -m tek_controller.viewer_host`.

## 2. Start a provider runtime

For a notebook provider, create a secret named `TEN_SESSION_SECRET` with the
Controller-generated value (legacy `TEK_SESSION_SECRET` is still accepted by
the runtime) and run the notebook/runtime cell. For another
provider, use its actual permitted execution mechanism; do not assume SSH or a
launch API. The Runtime prints only `host` and `pair`, never the secret.

Optional environment selectors:

```text
TEN_PROVIDER_ID=<stable provider identifier>
TEN_PROVIDER_NAME=<human label>
TEN_TUNNEL=cloudflare        # or relay when the relay is actually configured
TEN_EXPORT_DIR=<provider-side export directory>
# legacy TEK_* names remain accepted
```

## 3. Window VNC: required 16-step evidence

Record pass/fail, provider, date, guest ISO, acceleration, and evidence for each:

1. In TEN Controller, open **Connection**, enter the printed host, and confirm
   the pair code matches the generated secret.
2. Click **Fetch & Connect**. Confirm a validated descriptor, real provider,
   resources, and `booting` guest state appear.
3. Click **Open Display**. Confirm a dedicated native Windows window opens and
   no default browser/tab opens.
4. Confirm the kickoff authenticates automatically and no VNC password prompt
   appears.
5. Confirm the real guest display is visible (not a test pattern or placeholder).
6. Type visibly changing text and confirm live framebuffer updates.
7. Test normal keys, arrows, Enter, Backspace, Ctrl+C, and Alt+key combinations.
8. Move the pointer, click both buttons where supported, drag, and scroll.
9. Use the viewer toolbar **Ctrl+Alt+Del**. OS-reserved shortcuts such as
   Alt+Tab and the Windows key remain outside this requirement.
10. Enter and leave **Fullscreen**; confirm scale-to-fit and input still work.
11. Click **Reconnect** after a network interruption and confirm the display
    recovers if the Runtime is still alive.
12. Test **Reset VM** and confirm an actual guest reboot. Then test
    **Shutdown VM** and confirm QEMU stops without a false success message.
13. Close the viewer window. Confirm the VM is still alive via Runtime status.
14. Reopen the viewer. Confirm a fresh single-use kickoff reconnects to the same
    session and no password is requested.
15. With the VM stopped, use **Export Disk**. Confirm a QCOW2 file exists at the
    provider-side path returned by `/tek/control`; record size and checksum.
16. Close TEN Controller. Confirm its viewer child closes and no TEN/QEMU process
    is created or killed locally by that action. The remote VM lifecycle remains
    under the Runtime, not the window.

For step 16, an intentional Runtime shutdown/export flow should be used when a
remote disk is needed; closing a window is never the persistence mechanism.

## 4. Terminal and metrics (separate from desktop input)

- Open **Open Terminal**. It should report the isolated sandbox state. Run
  `printf 'TEN_OK\n'`, `id`, `pwd`, `touch /workspace/ten-write-test`, and
  `touch /etc/ten-write-test`; verify the workspace write succeeds and `/etc`
  write fails. Verify `/tmp` is private, network access is unavailable, and
  there is no host-root fallback if Bubblewrap is missing. This shell runs on
  the provider's Linux host, not inside the guest VM.
- Refresh host metrics. Confirm CPU/RAM/disk are labeled **HOST** and guest
  allocation is shown separately. Do not infer guest utilization from host data.

## 5. Ten tests per OS, in the mandatory sequence

Test Alpine, Ubuntu Server, Arch, Ubuntu Desktop, Linux Mint, Fedora, Windows 7,
Windows 8.1, Windows 10, then Windows 11. For each, record:

1. **Boot:** real installer/desktop reached.
2. **Display:** real framebuffer and live updates in Window VNC.
3. **Keyboard:** normal and special keys.
4. **Mouse:** movement, buttons, drag, scroll where supported.
5. **Storage:** read/write inside the guest and correct disk capacity.
6. **Network:** an actual guest network operation, if the guest config permits.
7. **Restart:** reset returns to a working guest.
8. **Shutdown:** QEMU stops cleanly; forced escalation is reported honestly.
9. **Persistence:** stop, restore/reattach the disk, and verify prior data.
10. **Export:** stopped-VM QCOW2 export exists, checksum matches on restore.

Do not mark an OS compatible because QEMU started, a VNC port responded, or a
disk existed during one session. Record blockers in `docs/os-compatibility.md`
before proceeding to the next OS.

## 6. Isolation evidence (required for the Final security profile)

The default guest network is `network="restricted"`: QEMU uses
`-nic user,model=virtio,restrict=on`, which blocks guest access to the host and
prevents routed outbound traffic. Use `network="user"` only when outbound guest
networking is intentionally required, or `network="none"` for no NIC. Record
which profile was used for every OS row.

QEMU seccomp is requested by default. After QEMU starts, record the actual
process value (expected `Seccomp: 2` on a supporting Linux host):

```python
from tek_runtime import qemu
print(qemu.pid())
# Run in the provider shell, replacing <PID> with the printed value:
# grep Seccomp /proc/<PID>/status
```

A unit test of QEMU arguments is not isolation evidence. If QEMU rejects the
sandbox or the process does not report mode 2, mark the isolation check failed
and document the provider limitation; do not silently downgrade the profile.

## 7. Windows 11 prerequisites

Use x86_64, at least 4096 MB RAM and 64 GB disk, q35, UEFI Secure Boot firmware,
and TPM 2.0 through `swtpm`. Missing firmware or `swtpm` is a hard validation
error, not a supported configuration. A provider that cannot supply these
resources is incompatible with this guest test, not with TEN generally.
