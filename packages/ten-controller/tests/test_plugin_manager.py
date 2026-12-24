"""Plugin manager: grants, lifecycle, policy and real process isolation."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tek_controller.plugins.manager import PluginError, PluginManager
from tek_controller.settings import Settings

BENIGN = (
    "def register(api):\n"
    "    status = api.vm.status()\n"
    "    api.log('vm state: ' + str(status['session_state']))\n"
    "    api.log('status ok')\n"
)


def make_source(tmp_path, *, plugin_id="demo", permissions=("vm.read",), code=BENIGN, version="1.0.0"):
    source = tmp_path / plugin_id
    source.mkdir(parents=True, exist_ok=True)
    (source / "manifest.json").write_text(json.dumps({
        "id": plugin_id, "name": plugin_id, "version": version, "author": "test",
        "description": "test plugin", "min_ten_version": "9.1.0",
        "entry_point": "main.py:register", "permissions": list(permissions),
        "dependencies": [],
    }), encoding="utf-8")
    (source / "main.py").write_text(code, encoding="utf-8")
    return source


def fake_app(tmp_path):
    return SimpleNamespace(
        session=SimpleNamespace(state=SimpleNamespace(value="ready")),
        descriptor=None, _live_host="", root=None,
        settings=Settings(), settings_path=tmp_path / "settings.json",
        vm_action=lambda action: None,
        # Stand-in for TekControllerApp.post: the real one marshals onto the
        # Tk main thread; the fake has no Tk, so run inline.
        post=lambda callback, *args, **kwargs: callback(*args, **kwargs),
    )


def manager(tmp_path):
    return PluginManager(fake_app(tmp_path), tmp_path / "plugins")


def test_install_and_discover(tmp_path):
    mgr = manager(tmp_path)
    source = make_source(tmp_path)
    mgr.install(source)
    plugins = mgr.discover()
    assert len(plugins) == 1
    assert plugins[0]["id"] == "demo"
    assert plugins[0]["enabled"] is False
    assert (tmp_path / "plugins" / "demo" / "main.py").exists()


def test_install_twice_is_rejected(tmp_path):
    mgr = manager(tmp_path)
    source = make_source(tmp_path)
    mgr.install(source)
    with pytest.raises(PluginError) as exc:
        mgr.install(source)
    assert exc.value.code == "ALREADY_INSTALLED"


def test_enable_requires_explicit_grants(tmp_path):
    mgr = manager(tmp_path)
    mgr.install(make_source(tmp_path))
    with pytest.raises(PluginError) as exc:
        mgr.enable("demo")
    assert exc.value.code == "PERMISSION_REQUIRED"
    assert exc.value.details["permissions"] == ["vm.read"]


def test_enable_rejects_unsupported_permissions(tmp_path):
    mgr = manager(tmp_path)
    mgr.install(make_source(tmp_path, permissions=("system.command",)))
    mgr.grant("demo", ["system.command"])
    with pytest.raises(PluginError) as exc:
        mgr.enable("demo")
    assert exc.value.code == "UNSUPPORTED_PERMISSIONS"


def test_install_rejects_a_policy_violation(tmp_path):
    mgr = manager(tmp_path)
    source = make_source(tmp_path, code="import keyboard\ndef register(api):\n    pass\n")
    with pytest.raises(Exception) as exc:
        mgr.install(source)
    assert "keyboard" in str(exc.value)
    assert not (tmp_path / "plugins" / "demo").exists()


def test_grant_enable_disable_with_a_fake_process(tmp_path, monkeypatch):
    started = []

    class FakeProcess:
        def __init__(self, manager, manifest, path):
            started.append(manifest.id)

        def stop(self):
            started.append("stopped")

    monkeypatch.setattr("tek_controller.plugins.manager.PluginProcess", FakeProcess)
    mgr = manager(tmp_path)
    mgr.install(make_source(tmp_path))
    mgr.grant("demo", ["vm.read"])
    mgr.enable("demo")
    assert started == ["demo"]
    assert mgr.discover()[0]["enabled"] is True
    mgr.disable("demo")
    assert started[-1] == "stopped"
    assert mgr.discover()[0]["enabled"] is False


def test_uninstall_removes_the_plugin(tmp_path):
    mgr = manager(tmp_path)
    mgr.install(make_source(tmp_path))
    mgr.uninstall("demo")
    assert not (tmp_path / "plugins" / "demo").exists()
    assert mgr.discover() == []


def test_update_requires_a_newer_version(tmp_path):
    mgr = manager(tmp_path)
    mgr.install(make_source(tmp_path))
    with pytest.raises(PluginError) as exc:
        mgr.update("demo", make_source(tmp_path, version="1.0.0"))
    assert exc.value.code == "NOT_NEWER"
    mgr.update("demo", make_source(tmp_path, version="1.1.0"))
    assert mgr._manifest_for("demo").version == "1.1.0"


def test_runtime_permission_is_checked_again(tmp_path):
    mgr = manager(tmp_path)
    source = make_source(tmp_path)
    manifest = mgr.install(source)
    response = mgr._api_call(manifest, {"id": 1, "method": "vm.status", "params": {}})
    assert response["error"]["code"] == "PLUGIN_PERMISSION_DENIED"
    mgr.grant("demo", ["vm.read"])
    response = mgr._api_call(manifest, {"id": 2, "method": "vm.status", "params": {}})
    assert response["result"]["session_state"] == "ready"
    assert "secret" not in json.dumps(response).lower()


def test_unknown_api_is_rejected(tmp_path):
    mgr = manager(tmp_path)
    manifest = mgr.install(make_source(tmp_path))
    response = mgr._api_call(manifest, {"id": 3, "method": "system.exec", "params": {}})
    assert response["error"]["code"] == "UNKNOWN_API"


def test_plugin_child_does_not_inherit_controller_secrets(monkeypatch):
    from tek_controller.plugins.process import _child_env
    monkeypatch.setenv("TEN_SESSION_SECRET", "top-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "also-secret")
    monkeypatch.setenv("PATH", "C:\\Python314")
    env = _child_env()
    assert "TEN_SESSION_SECRET" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["PATH"] == "C:\\Python314"
    assert env["PYTHONIOENCODING"] == "utf-8"


@pytest.mark.timeout(60)
def test_real_subprocess_round_trip(tmp_path):
    mgr = manager(tmp_path)
    mgr.install(make_source(tmp_path))
    mgr.grant("demo", ["vm.read"])
    mgr.enable("demo")
    try:
        deadline = time.monotonic() + 30
        target = tmp_path / "plugins" / "audit.log"
        while time.monotonic() < deadline:
            text = target.read_text(encoding="utf-8") if target.exists() else ""
            if "status ok" in text:
                break
            time.sleep(0.2)
        else:
            pytest.fail("the isolated plugin never reported its status")
        assert "api demo: vm.status" in text
    finally:
        mgr.close()
