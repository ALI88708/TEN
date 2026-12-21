"""Fail-closed Bubblewrap sandbox for the remote interactive terminal.

The shell exposes normal Linux commands but only sees a minimal read-only
system tree, a private /tmp and the selected notebook workspace. Network and
all namespaces are isolated. This is a container-style boundary, not a separate
VM; the host kernel remains shared.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


class TerminalSandboxError(RuntimeError):
    """The host cannot provide the required isolated terminal sandbox."""


class TerminalSandbox:
    _BROAD_PATHS = {"/", "/home", "/root", "/tmp", "/usr", "/var", "/etc", "/opt", "/mnt", "/media", "/run", "/srv"}

    @classmethod
    def _too_broad(cls, path: Path) -> bool:
        value = os.path.realpath(str(path))
        broad = set(cls._BROAD_PATHS)
        for item in cls._BROAD_PATHS:
            broad.add(os.path.realpath(item))
        home_roots = {"/home", os.path.realpath("/home")}
        return value in broad or os.path.dirname(value) in home_roots

    def __init__(self, *, workspace: str | None = None, bwrap: str | None = None):
        self.workspace = Path(workspace or self._find_workspace()).resolve()
        self.bwrap = bwrap or shutil.which("bwrap")
        self.prlimit = shutil.which("prlimit")
        self._etc_tmp: tempfile.TemporaryDirectory | None = None
        self._home_tmp: tempfile.TemporaryDirectory | None = None
        self._disable_userns_supported = False
        if self.bwrap:
            try:
                help_result = subprocess.run(
                    [self.bwrap, "--help"], capture_output=True, text=True, timeout=5,
                )
                help_text = (help_result.stdout or "") + (help_result.stderr or "")
                self._disable_userns_supported = "--disable-userns" in help_text
            except (OSError, subprocess.SubprocessError):
                pass
        if not self.bwrap:
            raise TerminalSandboxError(
                "Bubblewrap is not installed; refusing to start an unrestricted host shell."
            )
        if not self.prlimit:
            raise TerminalSandboxError(
                "prlimit is unavailable; refusing to start a shell without hard resource limits."
            )
        if self._too_broad(self.workspace):
            raise TerminalSandboxError("The selected terminal workspace is too broad.")
        if not self.workspace.is_dir():
            raise TerminalSandboxError("The notebook workspace is unavailable.")

    @staticmethod
    def _find_workspace() -> str:
        candidates = (
            os.environ.get("TEN_TERMINAL_WORKSPACE"),
            os.environ.get("TEN_EXPORT_DIR"),
            os.environ.get("TEK_EXPORT_DIR"),
            "/mnt/workspace",
        )
        for item in candidates:
            if item and os.path.isdir(item):
                resolved = os.path.realpath(item)
                if not TerminalSandbox._too_broad(Path(resolved)):
                    return resolved
        raise TerminalSandboxError(
            "No safe notebook workspace found; configure TEN_TERMINAL_WORKSPACE."
        )

    def _minimal_etc(self) -> str:
        """Build a small session-private /etc; never bind host /etc wholesale."""
        self._etc_tmp = tempfile.TemporaryDirectory(prefix="ten-terminal-etc-")
        root = Path(self._etc_tmp.name)
        (root / "passwd").write_text(
            "sandbox:x:65534:65534:Sandbox shell:/home/sandbox:/bin/bash\n", encoding="utf-8",
        )
        (root / "group").write_text("sandbox:x:65534:\n", encoding="utf-8")
        (root / "hosts").write_text("127.0.0.1 localhost\n::1 localhost\n", encoding="utf-8")
        (root / "nsswitch.conf").write_text(
            "passwd: files\ngroup: files\nhosts: files\n", encoding="utf-8",
        )
        alternatives = Path("/etc/alternatives")
        if alternatives.is_dir():
            shutil.copytree(alternatives, root / "alternatives", symlinks=True)
        loader_cache = Path("/etc/ld.so.cache")
        if loader_cache.is_file():
            shutil.copy2(loader_cache, root / "ld.so.cache")
        return str(root)

    def command(self) -> list[str]:
        """Build the exact Bubblewrap command; no host-root or network fallback."""
        etc_root = self._minimal_etc()
        self._home_tmp = tempfile.TemporaryDirectory(prefix="ten-terminal-home-")
        cmd = [
            self.bwrap,
            "--die-with-parent",
            "--unshare-all",
            "--unshare-user",            # mandatory (not the best-effort variant in --unshare-all)
            "--unshare-net",             # no provider-network path even if bwrap defaults change
            "--uid", "65534", "--gid", "65534",
            "--new-session",             # isolate terminal job-control/session ioctls
            "--hostname", "ten-sandbox",
            "--cap-drop", "ALL",         # no Linux capabilities inside the shell namespace
            "--dir", "/usr",
            "--ro-bind", "/usr", "/usr",
            "--symlink", "/usr/bin", "/bin",
            "--symlink", "/usr/sbin", "/sbin",
            "--symlink", "/usr/lib", "/lib",
            "--dir", "/etc",
            "--ro-bind", f"{etc_root}/passwd", "/etc/passwd",
            "--ro-bind", f"{etc_root}/group", "/etc/group",
            "--ro-bind", f"{etc_root}/hosts", "/etc/hosts",
            "--ro-bind", f"{etc_root}/nsswitch.conf", "/etc/nsswitch.conf",
            "--dir", "/etc/alternatives",
        ]
        if Path("/usr/lib64").exists():
            cmd += ["--symlink", "/usr/lib64", "/lib64"]
        if (Path(etc_root) / "alternatives").is_dir():
            cmd += ["--ro-bind", f"{etc_root}/alternatives", "/etc/alternatives"]
        if (Path(etc_root) / "ld.so.cache").is_file():
            cmd += ["--ro-bind", f"{etc_root}/ld.so.cache", "/etc/ld.so.cache"]
        cmd += [
            "--dir", "/etc/ssl",
            "--dir", "/etc/ssl/certs",
        ]
        certs = Path("/etc/ssl/certs")
        if certs.is_dir():
            cmd += ["--ro-bind", str(certs), "/etc/ssl/certs"]
        cmd += [
            "--perms", "01777",
            "--size", "536870912",       # cap private scratch at 512 MiB
            "--tmpfs", "/tmp",           # ephemeral scratch, private to this terminal
            "--dir", "/home",
            "--bind", self._home_tmp.name, "/home/sandbox",  # per-terminal ephemeral home
            "--dir", "/workspace",
            "--bind", str(self.workspace), "/workspace",  # sole persistent writable host mount
            "--dir", "/dev",
            "--dev", "/dev",
            "--dir", "/proc",
            "--proc", "/proc",           # procfs belongs to the private PID namespace
            "--chdir", "/workspace",
            "--clearenv",
            "--setenv", "HOME", "/home/sandbox",
            "--setenv", "PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "--setenv", "TERM", "xterm-256color",
            "--setenv", "COLUMNS", "100",
            "--setenv", "LINES", "30",
            "--setenv", "PS1", "sandbox:\\w\\$ ",
            "--setenv", "HISTFILE", "/dev/null",
            "--", self.prlimit,
            "--core=0:0", "--cpu=7200:7200",
            "--fsize=2147483648:2147483648", "--nofile=128:128", "--",
            "/bin/bash", "--norc", "--noprofile", "-i",
        ]
        if self._disable_userns_supported:
            cmd[cmd.index("--cap-drop"):cmd.index("--cap-drop")] = ["--disable-userns"]
        return cmd

    def close(self) -> None:
        if self._etc_tmp is not None:
            self._etc_tmp.cleanup()
            self._etc_tmp = None
        if self._home_tmp is not None:
            self._home_tmp.cleanup()
            self._home_tmp = None

    def __enter__(self) -> "TerminalSandbox":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
