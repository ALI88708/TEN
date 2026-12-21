# Testing status

## Executed on this Windows 10 host

- Core platform adapter tests.
- Controller native-display backend and unsupported-path tests.
- Windows installer PowerShell parse check; Linux/macOS shell `bash -n` checks.
- Reproducible platform bundle build and notebook release tests.
- Existing Runtime, Controller, MESH, SENTRY and API-key suites.

## Not executed here

- Real Linux desktop, X11 or Wayland guest display.
- Real macOS Intel or Apple Silicon application, Keychain, Gatekeeper or
  notarization test.
- Windows ARM64.
- Real Linux QEMU guest or real provider/tunnel test.
- Real SENTRY kernel/nftables/TAP verification.
- Distribution-specific package installation (Fedora, Arch, Mint).

`.github/workflows/cross-platform.yml` is prepared to run these suites on
Windows, Ubuntu, macOS Intel and Apple Silicon, but no CI result is claimed here.
Do not mark those platforms Verified until actual CI/physical-host evidence
exists.
