# TEN V9 Known Limitations and Blockers

## External verification blockers

- No live provider was available in this development run. Cloudflare tunnel,
  real remote QEMU, live Window VNC pixels, and guest keyboard/mouse are **not
  real-world verified** here.
- QEMU and websockify are not installed on this Windows Controller, so Runtime
  tests that require them remain **skipped**, not passed. The existing isolated
  native-window smoke used the real generated viewer page with a stub RFB
  module; it did not prove a guest connection.
- The ten-OS matrix has not been executed. Windows 11 has static requirement
  validation only, not installation or compatibility evidence.
- No real remote Linux SSH server was tested. `SSHProviderAdapter` quotes and
  executes commands through system `ssh`, but remote bootstrap, resource probing,
  and cancellation semantics need provider verification. Killing local SSH can
  leave the remote process alive. The current Controller UI's primary launch
  flow remains manual-notebook/descriptor based; a complete one-click SSH
  bootstrap wizard is not implemented.

## TEN SENTRY verification limits

- SENTRY's per-VM TAP/nftables/NAT/dnsmasq design and failure paths are covered
  by unit and simulated integration tests, plus real Tk UI tests. Those do not
  prove kernel enforcement.
- No real Linux, VM, privileged-guest, provider, tunnel, VM-to-VM, IPv6-leak or
  performance test was available on this Windows machine. The gated real Linux
  test is `tests/sentry/test_real_linux.py`; it is skipped, not passed.
- Provider-specific public management addresses require explicit protected
  CIDRs. Forwarding restoration cannot account for a non-TEN process changing
  `ip_forward` concurrently. See `docs/sentry/README.md`.

## Final security-profile limits

- The default guest network is intentionally restricted. Outbound guest
  networking requires an explicit `network="user"` configuration and must be
  tested separately; the restricted profile cannot access the host or Internet.
- QEMU seccomp is requested and its argv is tested, but actual `Seccomp: 2`
  process status and host/guest network isolation are not live-verified on this
  Windows development machine. Do not infer isolation from argument tests.
- Viewer cookies expire after 15 minutes. The in-window Reconnect action cannot
  renew an expired cookie; reopen the display from the Controller.
- Raw QEMU options that could replace TEN's network/display/QMP boundary or
  attach host devices are rejected. Any provider that cannot support the
  requested sandbox must report failure rather than silently downgrading.

## V9 Final development features (QCOW2, snapshots, plugins)

- The QCOW2 library, upload channel, disk-snapshot manager and plugin system
  are covered by automated tests (including a real isolated plugin process),
  but **no live provider session has exercised them yet**: no multi-GB upload
  over a real tunnel, no snapshot restore on a real QEMU disk, no third-party
  plugin in production. Treat these as integration-tested locally, not
  real-world verified.
- qemu-img is not installed on this Windows Controller, so QCOW2 validation
  here used the header parser. The qemu-img code path is exercised on the
  runtime, not on this machine.
- Export download is tested against a real `ExportStore` and a fake transport,
  not a live multi-GB transfer through a tunnel. The runtime keeps export files
  in its export directory (`TEN_EXPORT_DIR`, else the working directory), so a provider that
  refuses very large files still limits the export, even though TEN itself no
  longer depends on the notebook Output tab.
- Plugin process isolation is not an OS sandbox (see docs/plugins.md); the
  static policy is a best-effort gate and cannot prove a plugin benign.
- Snapshots are disk-only and require a stopped VM. No RAM/device state, and no
  snapshot is a backup on temporary provider storage.

## GPU and autotune limits (V9.1)

- **A GPU cannot be passed into the VM on container providers** (hosted
  ModelScope, Modal, Colab). Those environments expose `/dev/nvidia*` to a
  container, not a PCI device with IOMMU, so there is nothing to pass through.
  TEN reports `gpu.mode = container-only` and `resolved = none`; it does not
  simulate a GPU inside the guest.
- Real `vfio-pci` passthrough needs bare-metal Linux (or a VM whose hypervisor
  exposes IOMMU to the nested guest), IOMMU enabled, `/dev/vfio`, root, and a
  GPU in an isolated IOMMU group. The host's boot/primary GPU is refused unless
  explicitly allowed, because the host loses its display.
- `passthrough-compute` keeps the virtual adapter for VNC and adds the physical
  card for CUDA/ROCm. `passthrough-display` makes the card the primary VGA:
  QEMU's VNC cannot capture a passed-through framebuffer, so a physical monitor
  or a Looking Glass style capture is required. Looking Glass is not bundled.
- `virgl` accelerates guest OpenGL on the host GPU; it is not PCI passthrough
  and exposes no CUDA. It needs a `/dev/dri/renderD*` node, which CUDA
  containers usually lack.
- Guest GPU drivers (NVIDIA/AMD, virtio-win for Windows) are the user's
  responsibility. Rebinding a GPU to `vfio-pci` is reversible and TEN restores
  the host driver on stop/failure, but a hard host crash can leave the card
  bound until the next boot.
- The autotune profile is probed, not guaranteed: io_uring, seccomp and EGL are
  environment-dependent. Performance/display failures trigger one reported
  fallback (`degraded`); security settings and a requested physical GPU are
  never silently dropped. Argument-level tests do not prove live isolation or
  live passthrough.
- A CUDA API-remoting bridge (GVirtuS/rCUDA style) is intentionally **not**
  implemented: it supports only a subset of CUDA and lets guest code drive the
  host GPU, which weakens the isolation boundary.

## Functional limits

- `guest.state=booting` means the Runtime and VNC endpoint are ready, not that
  the guest OS finished booting. There is no guest agent to prove OS readiness.
- Automatic persistence is not claimed. Disks are temporary unless the provider
  explicitly supplies persistence. Export requires a stopped VM and produces a
  provider-side QCOW2 file; download/upload to Controller storage is not yet an
  authenticated transfer protocol.
- Export does not yet resume automatically into a new provider session. Attach
  the exported QCOW2 as `GuestConfig.disk_path` after validating it.
- Secure Boot OVMF and swtpm are validated/managed but not environment-tested.
  Other firmware variables, guest drivers, and Windows installation media are
  the user's responsibility. When a runtime has no Secure Boot OVMF build
  (common on hosted notebooks, where `apt-get install ovmf` ships only the plain
  build), TEN now boots UEFI **without** Secure Boot, prints a warning in the
  notebook log, and records `secure_boot: {requested: true, active: false}` in
  the descriptor instead of failing the session. Windows 11 still needs a host
  that provides Secure Boot firmware.
- TCG works without KVM but can be slow, especially for desktop and Windows
  guests. Host metrics are not guest utilization metrics.
- OS-reserved shortcuts (Alt+Tab, Windows key, secure Ctrl+Alt+Del) cannot be
  captured by a normal window. Use the viewer's Ctrl+Alt+Del toolbar action.

## Repository and packaging

- The source directory supplied for V9 has no `.git`; no local branch, commit,
  clean-tree, or push claim can be made. Upstream metadata names
  `https://github.com/ALI88708/TEN`; comparison used a temporary clone.
- `tek_core`, `tek_runtime`, and `tek_controller` remain compatibility import
  names and `ten/9` remains the session protocol. TEN V9 is the product release.
- Install `ten-core` before dependent packages from this source checkout. The
  previous stale editable install was repaired, but PATH for console scripts is
  environment-specific; `python -m tek_controller` is the reliable fallback.
