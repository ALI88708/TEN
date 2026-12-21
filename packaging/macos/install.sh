#!/usr/bin/env bash
# Build an unsigned TEN Controller.app on macOS Intel or Apple Silicon.
set -euo pipefail
APP="${1:-$HOME/Applications/TEN Controller.app}"
WHEELS_DIR="${2:-$(dirname "$0")/packages}"
RESOURCES="$APP/Contents/Resources"
mkdir -p "$APP/Contents/MacOS" "$RESOURCES"
python3 -m venv "$RESOURCES/venv"
"$RESOURCES/venv/bin/python" -m pip install --disable-pip-version-check --force-reinstall "$WHEELS_DIR"/*.whl
"$RESOURCES/venv/bin/python" -c 'import tek_controller, webview; print("imports verified")'
cat > "$APP/Contents/MacOS/ten-controller" <<EOF
#!/usr/bin/env bash
exec "$RESOURCES/venv/bin/python" -m tek_controller "\$@"
EOF
chmod +x "$APP/Contents/MacOS/ten-controller"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>TEN Controller</string>
  <key>CFBundleExecutable</key><string>ten-controller</string>
  <key>CFBundleIdentifier</key><string>local.ten.controller</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>9.1.0</string>
</dict></plist>
PLIST
echo "Built unsigned app: $APP ($(uname -m))"
echo "This app is NOT code-signed or notarized. Review Gatekeeper policy before distribution."
