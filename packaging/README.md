# Building and installing TEN Controller

## Reproduce all bundles

From the repository root:

```powershell
python tools/build_platform_packages.py
```

This builds the three wheels and writes `dist/platform/{windows,linux,macos}`
with `packages/*.whl` and the matching installer. No `.exe`, AppImage or `.dmg`
is claimed by this step.

## Windows 10/11 x64

```powershell
dist\platform\windows\install.ps1 -WheelsDir dist\platform\windows\packages
```

Per-user install under `%LOCALAPPDATA%/TEN`. No administrator is requested.
Microsoft WebView2 is required for the native display. Windows ARM64 is
unverified; DPAPI protects the Controller vault.

## Linux

```sh
dist/platform/linux/install.sh dist/platform/linux/packages
```

Per-user install under `$XDG_DATA_HOME/ten` or `~/.local/share/ten`. Review the
printed GTK/WebKitGTK dependency hint for Debian/Ubuntu/Mint, Fedora or Arch.
Root is not used by the installer. Runtime capabilities such as KVM/TAP/nftables
are detected separately.

## macOS Intel / Apple Silicon

```sh
dist/platform/macos/install.sh "$HOME/Applications/TEN Controller.app" dist/platform/macos/packages
```

Creates an **unsigned** `.app`. It is not code-signed or notarized; review
Gatekeeper and notarization before distributing to other users. Apple Silicon
guest architecture and performance are not verified. Keychain is not yet used;
the current macOS vault uses owner-only file permissions.

## Uninstall

- Windows: remove `%LOCALAPPDATA%/TEN` and any shortcut you created.
- Linux: remove `$XDG_DATA_HOME/ten` (or `~/.local/share/ten`).
- macOS: move the generated `.app` to Trash.

Controller settings/API-key vaults are separate under the platform config
directory; delete them explicitly only if you also want to remove stored keys.
