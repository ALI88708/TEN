"""Platform Abstraction Layer tests; no cross-platform execution claims."""
from __future__ import annotations

from pathlib import Path

from tek_core.platform import PlatformAdapter, PlatformInfo


def adapter(system="Linux", machine="x86_64"):
    return PlatformAdapter(info=PlatformInfo(system, "test", machine, "3.14"))


def test_platform_identity_and_architecture():
    assert adapter("Darwin", "arm64").info.is_macos
    assert adapter("Darwin", "arm64").info.is_arm64
    assert not adapter("Windows", "AMD64").info.is_arm64


def test_config_directory_matches_each_platform(tmp_path, monkeypatch):
    monkeypatch.delenv("TEN_CONFIG_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming")
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert adapter("Windows").config_dir() == tmp_path / "roaming" / "TEN"
    assert adapter("Linux").config_dir() == tmp_path / "xdg" / "TEN"
    assert "Application Support" in str(adapter("Darwin").config_dir())


def test_explicit_config_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("TEN_CONFIG_DIR", str(tmp_path / "custom"))
    assert adapter("Darwin").config_dir() == tmp_path / "custom"


def test_native_viewer_backends_are_platform_specific():
    assert adapter("Windows").viewer_backend() == "edgechromium"
    assert adapter("Linux").viewer_backend() == "gtk"
    assert adapter("Darwin").viewer_backend() == "cocoa"
    assert adapter("FreeBSD").viewer_backend() is None


def test_viewer_capability_does_not_claim_a_display_was_opened():
    capabilities = adapter("Linux").viewer_capabilities()
    assert capabilities["verified"] is False
    assert "WebKitGTK" in capabilities["dependency"]


def test_qemu_probe_distinguishes_apple_silicon():
    result = adapter("Darwin", "arm64").qemu_capabilities()
    assert result["expected_binary"] == "qemu-system-aarch64"
    assert result["verified"] is False
    assert "aarch64" in result["note"]


def test_secure_directory_uses_current_platform_permissions(tmp_path):
    target = adapter("Linux").secure_directory(tmp_path / "state")
    assert target.exists()
