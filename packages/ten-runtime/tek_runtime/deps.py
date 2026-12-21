"""Idempotent dependency installation. Raises RuntimeError on failure."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess


def _apt(*packages: str) -> None:
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    subprocess.run(
        ["apt-get", "-qq", "install", "-y", *packages],
        check=True, env=env, capture_output=True,
    )


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(
            f"Command failed: {' '.join(cmd)}\n{r.stderr.decode()[-1000:]}"
        )


def ensure_qemu() -> None:
    if shutil.which("qemu-system-x86_64"):
        return
    subprocess.run(["apt-get", "-qq", "update"], capture_output=True)
    _apt("qemu-system-x86", "qemu-utils")


def ensure_novnc() -> None:
    if shutil.which("websockify") and os.path.isdir("/usr/share/novnc"):
        return
    _apt("novnc", "websockify")


_CLOUDFLARED_DEST = "/usr/local/bin/cloudflared"


def ensure_cloudflared() -> None:
    existing = shutil.which("cloudflared")
    if existing:
        try:
            result = subprocess.run(
                [existing, "--version"], capture_output=True, timeout=15,
            )
            if result.returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
    dest = _CLOUDFLARED_DEST
    # Download to a temporary file first: writing straight to `dest` left a
    # truncated executable on failure, and shutil.which() would then treat
    # the broken file as installed forever.
    tmp = dest + ".part"
    _run([
        "curl", "-fsSL", "--retry", "3", "--connect-timeout", "20",
        "--max-time", "600", "--proto", "=https", "--proto-redir", "=https", "-o", tmp,
        "https://github.com/cloudflare/cloudflared/releases/latest/download/"
        "cloudflared-linux-amd64",
    ])
    try:
        with open(tmp, "rb") as f:
            magic = f.read(4)
        if magic != b"\x7fELF":
            raise RuntimeError(
                "Downloaded cloudflared is not an ELF executable "
                f"(magic {magic!r}); refusing to install."
            )
        os.replace(tmp, dest)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    os.chmod(dest, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP |
             stat.S_IROTH | stat.S_IXOTH)


def ensure_terminal_sandbox() -> bool:
    """Install Bubblewrap and prlimit if possible; terminal remains fail-closed otherwise."""
    missing = []
    if shutil.which("bwrap") is None:
        missing.append("bubblewrap")
    if shutil.which("prlimit") is None:
        missing.append("util-linux")
    if not missing:
        return True
    if shutil.which("apt-get") is None or getattr(os, "geteuid", lambda: 1)() != 0:
        return False
    try:
        subprocess.run(["apt-get", "-qq", "update"], capture_output=True, timeout=180)
        _apt(*missing)
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return False
    return shutil.which("bwrap") is not None and shutil.which("prlimit") is not None


def ensure_sentry() -> None:
    """Install only the tools SENTRY needs; the caller still verifies them."""
    missing = [
        package for package, binary in (
            ("iproute2", "ip"), ("nftables", "nft"), ("dnsmasq", "dnsmasq"),
        ) if shutil.which(binary) is None
    ]
    if not missing:
        return
    subprocess.run(["apt-get", "-qq", "update"], capture_output=True)
    _apt(*missing)


def install_all() -> None:
    ensure_qemu()
    ensure_novnc()
    ensure_cloudflared()
    if not ensure_terminal_sandbox():
        print("  WARN: bubblewrap/prlimit unavailable; remote terminal will be disabled (fail-closed).")
