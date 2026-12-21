# Linux installation

Supported build targets are Linux x86_64 distributions; actual runtime support
varies by provider and privileges.

1. Install Python 3.14, venv, Tk and (for native display) GTK3/WebKitGTK/GI.
2. Run `python tools/build_platform_packages.py`.
3. Run `dist/platform/linux/install.sh dist/platform/linux/packages`.
4. Start `$XDG_DATA_HOME/ten/ten-controller` or
   `~/.local/share/ten/ten-controller`.

Debian/Ubuntu/Mint: `python3-gi gir1.2-webkit2-4.0`. Fedora/Arch package names
are printed by the installer as hints only. Root is not used for installation.
KVM, TAP, nftables, dnsmasq and CAP_NET_ADMIN remain runtime-detected; SENTRY is
not guaranteed by installing the Controller.

No systemd unit is installed. Fedora, Arch, Mint and other distributions need
real-host verification before being called Verified.
