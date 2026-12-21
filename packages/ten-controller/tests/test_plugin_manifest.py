"""Plugin manifest, permission vocabulary and the static safety policy."""
from __future__ import annotations

import json

import pytest

from tek_controller.plugins.manifest import ManifestError, load_manifest
from tek_controller.plugins.permissions import KNOWN_PERMISSIONS, PermissionError, require
from tek_controller.plugins.policy import PolicyError, scan_source


def write_manifest(tmp_path, **overrides):
    data = {
        "id": "hello-ten",
        "name": "Hello TEN",
        "version": "1.0.0",
        "author": "Example",
        "description": "Demo plugin",
        "min_ten_version": "9.1.0",
        "entry_point": "main.py:register",
        "permissions": ["ui.register", "vm.read"],
        "dependencies": [],
    }
    data.update(overrides)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_valid_manifest_is_loaded(tmp_path):
    manifest = load_manifest(write_manifest(tmp_path))
    assert manifest.id == "hello-ten"
    assert manifest.entry_module == "main.py"
    assert manifest.entry_callable == "register"
    assert manifest.permissions == ("ui.register", "vm.read")


def test_manifest_rejects_a_bad_id(tmp_path):
    with pytest.raises(ManifestError):
        load_manifest(write_manifest(tmp_path, id="../evil"))


def test_manifest_rejects_unknown_permissions(tmp_path):
    with pytest.raises(ManifestError):
        load_manifest(write_manifest(tmp_path, permissions=["ui.register", "god.mode"]))


def test_manifest_rejects_an_entry_point_outside_the_plugin(tmp_path):
    with pytest.raises(ManifestError):
        load_manifest(write_manifest(tmp_path, entry_point="../outside.py:register"))


def test_manifest_rejects_an_incompatible_ten_version(tmp_path):
    with pytest.raises(ManifestError):
        load_manifest(write_manifest(tmp_path, min_ten_version="99.0.0"))


def test_manifest_rejects_missing_required_fields(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"id": "x"}), encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifest(path)


def test_permission_requirement_is_explicit():
    require(("ui.register",), "ui.register")
    with pytest.raises(PermissionError) as exc:
        require(("vm.read",), "vm.manage")
    assert exc.value.permission == "vm.manage"
    assert "ui.register" in KNOWN_PERMISSIONS


def test_policy_rejects_global_input_capture():
    with pytest.raises(PolicyError):
        scan_source("import keyboard\nkeyboard.hook(print)")


def test_policy_rejects_windows_hook_apis():
    with pytest.raises(PolicyError):
        scan_source("import ctypes\nctypes.windll.user32.SetWindowsHookExW(13, 0, 0, 0)")


def test_policy_rejects_secret_harvesting():
    with pytest.raises(PolicyError):
        scan_source("def steal(app):\n    return app._live_secret\n")


def test_policy_rejects_cookie_and_token_reads():
    with pytest.raises(PolicyError):
        scan_source("text = open('cookies.txt').read()")


def test_policy_rejects_disabling_security():
    with pytest.raises(PolicyError):
        scan_source("manager.disable_security()")


def test_policy_accepts_a_benign_plugin():
    source = (
        "def register(api):\n"
        "    api.ui.register_page('hello', 'Hello', [{'type': 'label', 'text': 'hi'}])\n"
        "    return api.vm.status()\n"
    )
    scan_source(source)


def test_policy_reports_the_offending_line():
    with pytest.raises(PolicyError) as exc:
        scan_source("import os\nimport pynput\n")
    assert "pynput" in str(exc.value)
