"""V9 packaging contracts: TEN distribution names, tek_* import compatibility,
including the Windows-only GUI dependency split."""
from __future__ import annotations

import tomllib
from pathlib import Path

import tek_controller

ROOT = Path(__file__).resolve().parents[2]


def project(package: str) -> dict:
    with (ROOT / package / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)["project"]


def test_controller_is_v9_and_matches_the_package_version():
    assert tek_controller.__version__ == "9.1.0"
    assert project("ten-controller")["version"] == tek_controller.__version__


def test_per_user_installers_force_reinstall_same_version_wheels():
    for platform, installer in (("windows", "install.ps1"), ("linux", "install.sh"), ("macos", "install.sh")):
        text = (ROOT.parent / "packaging" / platform / installer).read_text(encoding="utf-8")
        assert "--force-reinstall" in text


def test_windows_update_launcher_verifies_the_active_code_before_launch():
    launcher = (ROOT.parent / "packaging" / "windows" / "update-and-run.cmd").read_text(encoding="utf-8")
    assert "--force-reinstall" in launcher
    assert 'set "WHEELS=%~dp0packages"' in launcher
    assert 'set "TEN_PY=%~dp0.venv\\Scripts\\python.exe"' in launcher
    assert "Active module:" in launcher
    assert "Paste Key control:" in launcher
    source = (ROOT / "ten-controller" / "tek_controller" / "views" / "connection.py").read_text(encoding="utf-8")
    assert 'secret_row, "Paste Key", self._paste_key, variant="secondary",\n            state="normal"' in source
    assert "-m tek_controller" in launcher


def test_controller_declares_core_and_windows_only_webview_dependencies():
    dependencies = project("ten-controller")["dependencies"]
    assert any(dep.startswith("ten-core>=9.0") for dep in dependencies)
    webview = next(dep for dep in dependencies if dep.startswith("pywebview"))
    assert "sys_platform == 'win32'" in webview


def test_controller_declares_the_terminal_websocket_dependency():
    dependencies = project("ten-controller")["dependencies"]
    assert any(dep.startswith("websocket-client>=1.8,<2") for dep in dependencies)


def test_controller_has_ten_and_compatibility_entry_points():
    scripts = project("ten-controller")["scripts"]
    assert scripts["ten-controller"] == "tek_controller.__main__:main"
    assert scripts["tek-controller"] == "tek_controller.__main__:main"


def test_repository_metadata_uses_the_ten_repository_name():
    assert project("ten-runtime")["urls"]["Repository"] == "https://github.com/ALI88708/TEN"


def test_runtime_and_core_do_not_pull_windows_gui_dependencies():
    for package in ("ten-runtime", "ten-core"):
        dependencies = project(package)["dependencies"]
        assert not any(dep.startswith("pywebview") for dep in dependencies)
        assert project(package)["version"] == "9.1.0"
