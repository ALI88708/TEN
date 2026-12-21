"""Audit requested TEN V9 fixes in the source tree and built ZIP components.

Run from any directory with: python tools/audit_release_fixes.py
The audit intentionally never prints credential values.
"""
from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
VERSION = "9.1.0"
checks: list[tuple[str, bool]] = []


def check(label: str, condition: bool) -> None:
    checks.append((label, bool(condition)))


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# Credentials cell: safe placeholder and explicit user guidance.
notebook_path = ROOT / "notebook" / "ten_runtime.ipynb"
notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
cell0 = "".join(notebook["cells"][0]["source"])
cell2 = "".join(notebook["cells"][2]["source"])
cell3 = "".join(notebook["cells"][3]["source"])
assignment = re.search(r'^YOUR_SECRET\s*=\s*(["\'])(.*?)\1', cell2, re.MULTILINE)
check("notebook credentials default is placeholder only",
      bool(assignment and assignment.group(2) == "xxxxxxxxxxxxxxxxxxxxxxxx"))
check("placeholder branch prints ACTION NEEDED",
      "ACTION NEEDED" in cell2 and "_PLACEHOLDER" in cell2)
check("managed API and external-secret paths documented",
      "Managed API key" in cell0 and "External secret" in cell0)
cell_sources = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
start_cell = next((source for source in cell_sources if "main(await_guest=True)" in source), "")
check("runtime start remains guest-picker mode", bool(start_cell))
for kind, wheel_name in (("core", f"ten_core-{VERSION}-py3-none-any.whl"), ("runtime", f"ten_runtime-{VERSION}-py3-none-any.whl")):
    match = re.search(rf"^{kind}_b64 = '([^']*)'", cell3, re.MULTILINE)
    dist_wheel = DIST / wheel_name
    check(f"notebook embedded {kind} wheel matches current dist wheel",
          bool(match and dist_wheel.is_file() and base64.b64decode(match.group(1)) == dist_wheel.read_bytes()))

# Controller paste-key UI and ISO picker regression fix.
conn_path = ROOT / "packages" / "ten-controller" / "tek_controller" / "views" / "connection.py"
conn = text(conn_path)
app = text(ROOT / "packages" / "ten-controller" / "tek_controller" / "app.py")
check("Paste Key button is constructed and explicitly enabled",
      'secret_row, "Paste Key", self._paste_key, variant="secondary",\n            state="normal"' in conn)
check("Paste Key clipboard handler and Ctrl+V are wired",
      "def _paste_key(self)" in conn and 'self.secret_display.bind("<Control-v>"' in conn)
check("ISO picker reopens after close",
      "def _needs_provision_prompt" in app and "not self._provision_dialog_alive()" in app)
iso_test = text(ROOT / "packages" / "ten-controller" / "tests" / "test_provision_prompt_reopen.py")
check("ISO picker reopen regression test is included",
      "test_closed_picker_reopens_on_next_fetch" in iso_test)

# Bundled platform wheels must match the current root controller wheel.
controller_wheel = DIST / f"ten_controller-{VERSION}-py3-none-any.whl"
wheel_bytes = controller_wheel.read_bytes()
with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as wheel:
    wheel_conn = wheel.read("tek_controller/views/connection.py").decode("utf-8")
    wheel_app = wheel.read("tek_controller/app.py").decode("utf-8")
    check("built controller wheel has enabled Paste Key",
          'secret_row, "Paste Key", self._paste_key, variant="secondary",\n            state="normal"' in wheel_conn)
    check("built controller wheel has ISO reopen fix",
          "def _needs_provision_prompt" in wheel_app and "not self._provision_dialog_alive()" in wheel_app)
for platform in ("windows", "linux", "macos"):
    packaged = DIST / "platform" / platform / "packages" / controller_wheel.name
    check(f"{platform} wheel synchronized with release wheel",
          packaged.is_file() and packaged.read_bytes() == wheel_bytes)

# Windows updater must use its own bundle-local venv, verify the imported module,
# and refuse to launch when the active source lacks the UI control.
launcher = text(ROOT / "packaging" / "windows" / "update-and-run.cmd")
check("Windows launcher creates/reuses its own venv and force-installs wheels",
      "%~dp0.venv\\Scripts\\python.exe" in launcher and "--force-reinstall" in launcher)
check("Windows launcher verifies active module before launch",
      "Active module:" in launcher and "Paste Key control:" in launcher and "-m tek_controller" in launcher)
for platform, installer in (("windows", "install.ps1"), ("linux", "install.sh"), ("macos", "install.sh")):
    check(f"{platform} installer refreshes same-version wheels",
          "--force-reinstall" in text(ROOT / "packaging" / platform / installer))

# Terminal is an authenticated TLS client to a fail-closed Bubblewrap policy.
sandbox_source = text(ROOT / "packages" / "ten-runtime" / "tek_runtime" / "terminal_sandbox.py")
authproxy_source = text(ROOT / "packages" / "ten-runtime" / "tek_runtime" / "authproxy.py")
terminal_ui = text(ROOT / "packages" / "ten-controller" / "tek_controller" / "views" / "terminal_window.py")
check("terminal policy requires Bubblewrap/prlimit and safe workspace (no host-shell fallback)",
      "Bubblewrap is not installed" in sandbox_source and "prlimit is unavailable" in sandbox_source
      and "--unshare-user" in sandbox_source
      and '"--bind", str(self.workspace), "/workspace"' in sandbox_source)
check("terminal sandbox disables network and drops capabilities",
      "--unshare-all" in sandbox_source and '"--cap-drop", "ALL"' in sandbox_source)
check("terminal system paths are read-only and workspace is sole persistent write mount",
      '"--ro-bind", "/usr", "/usr"' in sandbox_source
      and '"--bind", str(self.workspace), "/workspace"' in sandbox_source)
check("terminal endpoint invokes sandbox and does not launch direct Bash",
      "TerminalSandbox()" in authproxy_source and "shell_argv = sandbox.command()" in authproxy_source
      and "TERMINAL_SANDBOX_UNAVAILABLE" in authproxy_source)
check("terminal limits concurrent shells and has regression tests",
      "BoundedSemaphore(2)" in authproxy_source
      and "test_terminal_limits_concurrent_authenticated_shells" in text(ROOT / "packages" / "ten-runtime" / "tests" / "test_terminal_ws.py"))
check("terminal UI uses verified TLS and documents isolated shell",
      "ssl.create_default_context()" in terminal_ui and "TLSv1_2" in terminal_ui
      and "ISOLATED LINUX SHELL" in terminal_ui)
check("terminal security limitations and provider acceptance steps are documented",
      (ROOT / "docs" / "terminal-sandbox-security.md").is_file()
      and "shares the provider's host kernel" in text(ROOT / "docs" / "terminal-sandbox-security.md"))

runtime_wheel = DIST / f"ten_runtime-{VERSION}-py3-none-any.whl"
with zipfile.ZipFile(runtime_wheel) as wheel:
    sandbox_wheel = wheel.read("tek_runtime/terminal_sandbox.py").decode("utf-8")
    proxy_wheel = wheel.read("tek_runtime/authproxy.py").decode("utf-8")
    check("runtime wheel contains fail-closed sandbox and terminal concurrency cap",
          "--unshare-user" in sandbox_wheel and "prlimit is unavailable" in sandbox_wheel
          and "BoundedSemaphore(2)" in proxy_wheel)
for platform in ("windows", "linux", "macos"):
    packaged_runtime = DIST / "platform" / platform / "packages" / runtime_wheel.name
    try:
        with zipfile.ZipFile(io.BytesIO(packaged_runtime.read_bytes())) as wheel:
            packaged_sandbox = wheel.read("tek_runtime/terminal_sandbox.py")
        check(f"{platform} runtime wheel contains the sandbox", b"--unshare-user" in packaged_sandbox)
    except (OSError, zipfile.BadZipFile, KeyError):
        check(f"{platform} runtime wheel contains the sandbox", False)

# Policy and secret handling.
license_text = text(ROOT / "LICENSE")
check("third-party provider disclaimer retained",
      "THIRD-PARTY PROVIDER DISCLAIMER" in license_text)
runtime_apikey = text(ROOT / "packages" / "ten-runtime" / "tek_runtime" / "apikey.py")
check("legacy secret aliases are set by the credentials cell",
      "TEN_SESSION_SECRET" in cell2 and "TEK_SESSION_SECRET" in cell2)
check("managed API key generation and renewal code is present",
      "def generate_api_key" in runtime_apikey and "expires_at" in runtime_apikey)

failed = [label for label, passed in checks if not passed]
for label, passed in checks:
    print(f"{'PASS' if passed else 'FAIL'} | {label}")
print(f"Audit: {len(checks) - len(failed)} passed / {len(checks)} checks")
if failed:
    raise SystemExit(1)
