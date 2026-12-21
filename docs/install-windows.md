# Windows installation (Windows 10/11 x64)

1. Install Python 3.14 x64 and Microsoft WebView2 Runtime.
2. Run `python tools/build_platform_packages.py` from the repository.
3. Run `dist\platform\windows\install.ps1 -WheelsDir dist\platform\windows\packages`.
4. Start `%LOCALAPPDATA%/TEN/ten-controller.cmd`.

The installer is per-user and requests no Administrator privileges. The vault
uses current-user DPAPI. Windows ARM64 is not verified. Uninstall by deleting
`%LOCALAPPDATA%/TEN`; stored settings/keys under `%APPDATA%/TEN` require a
separate explicit decision.
