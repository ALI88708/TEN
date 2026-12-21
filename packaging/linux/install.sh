#!/usr/bin/env bash
# Per-user TEN Controller installer for Debian/Ubuntu-family systems.
set -euo pipefail
INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/ten"
WHEELS_DIR="${1:-$(dirname "$0")/packages}"
mkdir -p "$INSTALL_DIR"
python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/python" -m pip install --disable-pip-version-check --force-reinstall "$WHEELS_DIR"/*.whl
"$INSTALL_DIR/venv/bin/python" -c 'import tek_controller, webview; print("imports verified")'
cat > "$INSTALL_DIR/ten-controller" <<EOF
#!/usr/bin/env bash
exec "$INSTALL_DIR/venv/bin/python" -m tek_controller "\$@"
EOF
chmod +x "$INSTALL_DIR/ten-controller"
if [ -r /etc/os-release ]; then . /etc/os-release; else ID=unknown; fi
case "$ID" in
  ubuntu|debian|linuxmint)
    echo "Optional native-display dependencies: python3-gi gir1.2-webkit2-4.0" ;;
  fedora) echo "Optional native-display dependencies: python3-gobject webkitgtk4" ;;
  arch) echo "Optional native-display dependencies: python-gobject webkitgtk" ;;
  *) echo "Review GTK/WebKitGTK dependencies for your distribution." ;;
esac
echo "Installed. Run: $INSTALL_DIR/ten-controller"
echo "No root was used. QEMU/KVM/SENTRY capabilities are probed at runtime."
