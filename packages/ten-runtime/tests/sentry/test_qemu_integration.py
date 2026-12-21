"""QEMU/session wiring for SENTRY (simulated gateway, not a real VM test)."""
from __future__ import annotations

import json

from tek_runtime import qemu
from tek_runtime.guest_config import GuestConfig
from tek_runtime.tuning import QemuTuning
from tests.test_session_status import FakeBackend, _fast_session
from tests.test_session_tuning import _capture_qemu, _forward_capabilities, _patch_tuning


class ActiveGateway:
    tap_name = "ts0"

    def __init__(self, protected=True):
        self.protected = protected
        self.started = False
        self.stopped = False

    @property
    def active(self):
        return self.protected

    def start(self):
        self.started = True
        return self.status()

    def status(self):
        return {"state": "protected" if self.protected else "failed",
                "internet": "public-egress" if self.protected else "isolated"}

    def health(self):
        return self.status()

    def stop(self):
        self.stopped = True
        return self.status()

    def qemu_argv(self):
        if not self.protected:
            raise RuntimeError("not protected")
        return ["-netdev", "tap,id=sentry0,ifname=ts0,script=no,downscript=no",
                "-device", "virtio-net-pci,netdev=sentry0"]


def test_sentry_qemu_network_uses_tap_only_when_protected():
    active = ActiveGateway()
    assert "tap,id=sentry0" in " ".join(qemu.network_argv("sentry", active))
    assert qemu.network_argv("sentry", None) == ["-nic", "user,model=virtio,restrict=on"]
    assert qemu.network_argv("sentry", ActiveGateway(protected=False)) == [
        "-nic", "user,model=virtio,restrict=on"
    ]


def test_slirp_ipv6_suffix_is_not_applied_to_a_tap(monkeypatch):
    captured = {}

    class Process:
        pid = 123
        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        return Process()

    monkeypatch.setattr(qemu, "_proc", None)
    monkeypatch.setattr(qemu.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(qemu.os.path, "exists", lambda path: True)
    monkeypatch.setattr(qemu, "_qmp", lambda *a, **k: {})
    qemu.start(
        "/tmp/os.iso", 1, 512, "pw", network="sentry",
        gateway=ActiveGateway(), tuning=QemuTuning(net_ipv6=False),
    )
    assert any("tap,id=sentry0" in arg for arg in captured["cmd"])
    assert all("ipv6=off" not in arg for arg in captured["cmd"])


def test_session_starts_gateway_before_qemu_and_cleans_it_up(monkeypatch):
    from tek_runtime import session as module

    gate = ActiveGateway()
    monkeypatch.setattr(module, "SentryGateway", lambda **kwargs: gate)
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch)
    _forward_capabilities(monkeypatch)
    calls = _capture_qemu(monkeypatch)
    session._guest = GuestConfig(display_name="Ubuntu", network="sentry")
    session.start()
    try:
        assert gate.started is True
        assert calls["start"][0]["network"] == "sentry"
        assert calls["start"][0]["gateway"] is gate
        security = json.loads(session.descriptor_json)["environment"]["details"]["security_profile"]
        assert security["sentry"]["state"] == "protected"
        assert session.status()["sentry"]["internet"] == "public-egress"
        assert any(service.name == "sentry" for service in session._watchdog._services.values())
    finally:
        session.stop()
    assert gate.stopped is True


def test_gateway_failure_boots_isolated_never_unrestricted_slirp(monkeypatch):
    from tek_runtime import session as module

    gate = ActiveGateway(protected=False)
    monkeypatch.setattr(module, "SentryGateway", lambda **kwargs: gate)
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch)
    calls = _capture_qemu(monkeypatch)
    session._guest = GuestConfig(display_name="Ubuntu", network="sentry")
    session.start()
    try:
        assert calls["start"][0]["network"] == "restricted"
        assert calls["start"][0]["gateway"] is None
        assert session.status()["sentry"]["internet"] == "isolated"
    finally:
        session.stop()
