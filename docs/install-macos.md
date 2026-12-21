# macOS installation (Intel and Apple Silicon)

1. Install Python 3.14 for the machine architecture.
2. Run `python tools/build_platform_packages.py`.
3. Run `dist/platform/macos/install.sh "$HOME/Applications/TEN Controller.app" dist/platform/macos/packages`.
4. Open the generated `.app`.

This app is **unsigned and not notarized**. Do not describe it as Apple-verified;
review Gatekeeper and code-signing/notarization requirements before distribution.
The vault uses owner-only file permissions because Keychain integration is not
implemented yet.

Apple Silicon uses an `aarch64` QEMU capability probe. Guest architecture,
emulation and performance are unverified. Linux SENTRY is unsupported on macOS.
