"""Tests for dependency installation hardening (V9 audit)."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent.parent))
from tek_runtime import deps


def test_terminal_sandbox_dependency_is_detected_without_system_changes(monkeypatch):
    monkeypatch.setattr(deps.shutil, "which", lambda name: f"/usr/bin/{name}" if name in ("bwrap", "prlimit") else None)
    assert deps.ensure_terminal_sandbox() is True


@pytest.mark.skipif(os.name != "posix", reason="POSIX package managers only")
def test_terminal_sandbox_dependency_fails_closed_without_package_manager(monkeypatch):
    monkeypatch.setattr(deps.shutil, "which", lambda _name: None)
    monkeypatch.setattr(deps.os, "geteuid", lambda: 1000)
    assert deps.ensure_terminal_sandbox() is False


def test_cloudflared_rejects_non_elf_download(tmp_path, monkeypatch):
    """REGRESSION (V9 audit): never install a truncated/garbage binary.

    The old code curled straight into /usr/local/bin/cloudflared; a failed
    transfer left a broken executable that shutil.which() then treated as
    installed forever.
    """
    dest = tmp_path / "cloudflared"
    monkeypatch.setattr(deps.shutil, "which", lambda name: None)
    monkeypatch.setattr(deps, "_CLOUDFLARED_DEST", str(dest))

    def fake_run(cmd, **kwargs):
        out = cmd[cmd.index("-o") + 1]
        with open(out, "wb") as f:
            f.write(b"NOT AN ELF BINARY AT ALL")
        class Result:
            returncode = 0
        return Result()

    monkeypatch.setattr(deps, "_run", fake_run)

    with pytest.raises(RuntimeError, match="ELF"):
        deps.ensure_cloudflared()
    assert not dest.exists(), "garbage binary must never be installed"
    assert not (tmp_path / "cloudflared.part").exists(), "temp file must be cleaned up"


def test_existing_cloudflared_must_answer_version_before_being_reused(tmp_path, monkeypatch):
    dest = tmp_path / "cloudflared"
    dest.write_bytes(b"broken")
    monkeypatch.setattr(deps.shutil, "which", lambda name: str(dest))
    monkeypatch.setattr(deps, "_CLOUDFLARED_DEST", str(dest))

    class VersionResult:
        returncode = 1
    monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: VersionResult())
    downloads = []

    def fake_run(cmd, **kwargs):
        downloads.append(cmd)
        out = cmd[cmd.index("-o") + 1]
        with open(out, "wb") as stream:
            stream.write(b"\x7fELF" + b"\x00" * 16)
        class Result:
            returncode = 0
        return Result()

    monkeypatch.setattr(deps, "_run", fake_run)
    deps.ensure_cloudflared()
    assert downloads, "an existing but unusable cloudflared must be replaced"
    assert "--max-time" in downloads[0]
    assert dest.read_bytes().startswith(b"\x7fELF")


def test_cloudflared_accepts_valid_elf_and_leaves_no_part_file(tmp_path, monkeypatch):
    dest = tmp_path / "cloudflared"
    monkeypatch.setattr(deps.shutil, "which", lambda name: None)
    monkeypatch.setattr(deps, "_CLOUDFLARED_DEST", str(dest))

    def fake_run(cmd, **kwargs):
        out = cmd[cmd.index("-o") + 1]
        with open(out, "wb") as f:
            f.write(b"\x7fELF" + b"\x00" * 32)
        class Result:
            returncode = 0
        return Result()

    monkeypatch.setattr(deps, "_run", fake_run)
    deps.ensure_cloudflared()
    assert dest.exists()
    assert dest.read_bytes().startswith(b"\x7fELF")
    assert not (tmp_path / "cloudflared.part").exists(), "temp file must not remain"
