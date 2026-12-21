"""Platform Abstraction Layer for Controller-side OS differences.

Provider compatibility is deliberately separate: this module describes the OS
running TEN, not a remote notebook provider. Probes return capabilities and
limitations; they never claim an unexecuted platform is verified.
"""
from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PlatformInfo:
    system: str
    release: str
    machine: str
    python_version: str

    @property
    def is_windows(self) -> bool:
        return self.system == "Windows"

    @property
    def is_linux(self) -> bool:
        return self.system == "Linux"

    @property
    def is_macos(self) -> bool:
        return self.system == "Darwin"

    @property
    def is_arm64(self) -> bool:
        return self.machine.lower() in {"arm64", "aarch64"}


class PlatformAdapter:
    def __init__(self, *, info: PlatformInfo | None = None):
        self.info = info or PlatformInfo(
            system=platform.system(), release=platform.release(),
            machine=platform.machine(), python_version=platform.python_version(),
        )

    # -- directories ------------------------------------------------------
    def config_dir(self, app_name="TEN") -> Path:
        override = os.environ.get("TEN_CONFIG_DIR", "").strip()
        if override:
            return Path(override).expanduser()
        if self.info.is_windows:
            base = os.environ.get("APPDATA")
            return Path(base) / app_name if base else Path.home() / "AppData" / "Roaming" / app_name
        if self.info.is_macos:
            return Path.home() / "Library" / "Application Support" / app_name
        base = os.environ.get("XDG_CONFIG_HOME", "").strip()
        return Path(base) / app_name if base else Path.home() / ".config" / app_name

    def state_dir(self) -> Path:
        override = os.environ.get("TEN_STATE_DIR", "").strip()
        return Path(override).expanduser() if override else self.config_dir() / "state"

    def documents_dir(self) -> Path:
        if self.info.is_windows:
            try:
                import winreg

                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
                )
                value, _ = winreg.QueryValueEx(key, "Personal")
                if value:
                    return Path(value)
            except (OSError, ImportError):
                pass
        elif self.info.is_linux:
            config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
            user_dirs = config / "user-dirs.dirs"
            try:
                for line in user_dirs.read_text(encoding="utf-8").splitlines():
                    if line.startswith("XDG_DOCUMENTS_DIR="):
                        value = line.split("=", 1)[1].strip().strip('"')
                        return Path(value.replace("$HOME", str(Path.home())))
            except OSError:
                pass
        return Path.home() / "Documents"

    def temp_dir(self) -> Path:
        return Path(tempfile.gettempdir())

    @staticmethod
    def secure_directory(path: Path, mode=0o700) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(path, mode)
        return path

    # -- executables and processes ---------------------------------------
    def executable(self, name: str) -> str | None:
        return shutil.which(name)

    def subprocess_kwargs(self) -> dict:
        if self.info.is_windows:
            return {"creationflags": subprocess.CREATE_NO_WINDOW}
        return {}

    def open_folder(self, path: Path) -> None:
        target = str(Path(path))
        if self.info.is_windows:
            os.startfile(target)  # noqa: S606 - fixed local folder
        elif self.info.is_macos:
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])

    # -- native display ---------------------------------------------------
    def viewer_backend(self) -> str | None:
        if self.info.is_windows:
            return "edgechromium"
        if self.info.is_macos:
            return "cocoa"
        if self.info.is_linux:
            return "gtk"
        return None

    def viewer_capabilities(self) -> dict:
        backend = self.viewer_backend()
        package = importlib.util.find_spec("webview") is not None
        dependency = {
            "edgechromium": "Microsoft WebView2 Runtime",
            "gtk": "GTK3 + WebKitGTK + GIRepository",
            "cocoa": "macOS WebKit (WKWebView)",
        }.get(backend, "unsupported platform")
        return {
            "backend": backend,
            "package_available": package,
            "dependency": dependency,
            "available": bool(backend and package),
            "verified": False,  # capability detection is not a display test
            "reason": "" if backend and package else f"Missing {dependency} or unsupported platform.",
        }

    # -- QEMU capability report (not an execution claim) ------------------
    def qemu_capabilities(self) -> dict:
        system_binary = "qemu-system-aarch64" if self.info.is_arm64 else "qemu-system-x86_64"
        binary = self.executable(system_binary)
        kvm = self.info.is_linux and Path("/dev/kvm").exists()
        return {
            "system": self.info.system,
            "machine": self.info.machine,
            "binary": binary,
            "expected_binary": system_binary,
            "installed": bool(binary),
            "acceleration": "kvm" if kvm else "tcg",
            "kvm_available": bool(kvm),
            "supported_machine_report": "x86_64" if not self.info.is_arm64 else "aarch64",
            "verified": False,
            "note": (
                "QEMU detection only; guest boot is unverified on this platform."
                + (" Apple Silicon needs an aarch64 guest or emulation review." if self.info.is_arm64 else "")
            ),
        }


def default_platform() -> PlatformAdapter:
    return PlatformAdapter()
