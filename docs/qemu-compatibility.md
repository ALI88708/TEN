# QEMU compatibility and host boundaries

`tek_core.platform.qemu_capabilities()` reports the expected binary and host
architecture without claiming a boot test. It distinguishes x86_64 and aarch64,
checks Linux `/dev/kvm`, and reports TCG otherwise.

- Controller, Runtime and Guest are separate systems; a macOS Controller does not
  imply a macOS Runtime or Guest.
- Linux Runtime: KVM is used only when `/dev/kvm` is actually available; TCG is
  the fallback.
- Windows/macOS Controller: QEMU is normally remote. Local QEMU boot on these
  hosts is not verified by this phase.
- Apple Silicon: expect `qemu-system-aarch64`; x86_64 guest emulation needs a
  separate compatibility and performance review.
- SENTRY's TAP/nftables/dnsmasq implementation is Linux-only. Other systems must
  report Unsupported rather than silently using weaker networking.
- ISO/QCOW2/snapshot file formats are portable, but boot drivers, firmware,
  machine type and guest architecture still require real-VM verification.

No claim is made that Intel and Apple Silicon have identical virtualization
performance or feature support.
