from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from tek_core.capabilities import ProviderCapabilities
from tek_runtime import qemu
from tek_runtime.authproxy import AuthProxy
from tek_runtime.control import make_descriptor
from tek_runtime.crypto import generate_secret, make_cookie_value
from tek_runtime.session import RuntimeSessionState, TekSession
from tek_runtime.tunnels import TunnelBackend, TunnelResult


def test_descriptor_environment_is_optional_and_session_id_can_be_reused():
    secret = generate_secret()
    env = ProviderCapabilities("provider-x", "Provider X").to_dict()
    first_id, first = make_descriptor(secret, "https://host.example", {"vcpu": 1, "ram_mb": 512, "disk_gb": 2}, environment=env)
    second_id, second = make_descriptor(
        secret, "https://host.example", {"vcpu": 1, "ram_mb": 512, "disk_gb": 2},
        environment=env, session_id=first_id,
    )
    assert second_id == first_id
    assert json.loads(first)["environment"] == env
    assert json.loads(second)["environment"] == env
    _, plain = make_descriptor(secret, "https://host.example", {"vcpu": 1, "ram_mb": 512, "disk_gb": 2})
    assert "environment" not in json.loads(plain)


def test_descriptor_runtime_version_is_v9():
    _, raw = make_descriptor(generate_secret(), "https://host.example", {"vcpu": 1, "ram_mb": 512, "disk_gb": 2})
    assert json.loads(raw)["runtime_version"] == "9.1.0"


def test_loopback_relay_descriptor_preserves_the_actual_url_scheme():
    secret = generate_secret()
    _, raw = make_descriptor(secret, "http://127.0.0.1:16080", {"vcpu": 1, "ram_mb": 512, "disk_gb": 2})
    assert json.loads(raw)["display"]["url"] == "http://127.0.0.1:16080/tek/viewer"


class FakeBackend(TunnelBackend):
    def __init__(self):
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1
        return TunnelResult("https://session.example", "session.example", 443, False)

    def stop(self):
        self.stopped += 1

    def is_alive(self):
        return True


class FakeProxy:
    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.ready = None
        self.stopped = False

    def start(self):
        pass

    def mark_ready(self, session_id, descriptor_json, host):
        self.ready = (session_id, descriptor_json, host)

    def stop(self):
        self.stopped = True


def _fast_session(monkeypatch, backend):
    from tek_runtime import session as module

    monkeypatch.setattr(module, "detect_summary", lambda: {
        "cpu": 2, "ram_bytes": 4 * 1024**3,
        "disk_free_bytes": 10 * 1024**3, "has_kvm": False,
    })
    monkeypatch.setattr(module.deps, "install_all", lambda: None)
    monkeypatch.setattr(module, "prepare_iso", lambda spec: "/tmp/test.iso")
    monkeypatch.setattr(module.qemu, "start", lambda *a, **k: None)
    monkeypatch.setattr(module.qemu, "get_vnc_port", lambda: 5900)
    monkeypatch.setattr(module.qemu, "wait_vnc_ready", lambda port: None)
    monkeypatch.setattr(module.qemu, "is_alive", lambda: True)
    monkeypatch.setattr(module.qemu, "current_acceleration", lambda: "tcg")
    monkeypatch.setattr(module.qemu, "stop", lambda: None)
    monkeypatch.setattr(module.display, "start", lambda port: None)
    monkeypatch.setattr(module.display, "stop", lambda: None)
    monkeypatch.setattr(module, "AuthProxy", FakeProxy)
    monkeypatch.setattr(module, "environment_capabilities", lambda **kwargs: ProviderCapabilities("test", "Test"))
    return TekSession(secret=generate_secret(), tunnel_backend=backend)


def test_session_reaches_ready_with_booting_guest_and_stops_cleanly(monkeypatch):
    backend = FakeBackend()
    session = _fast_session(monkeypatch, backend)
    try:
        session.start()
        assert session.state is RuntimeSessionState.READY
        assert backend.started == 1
        descriptor = json.loads(session.descriptor_json)
        assert descriptor["guest"]["state"] == "booting", "VNC readiness is not guest OS readiness"
        assert descriptor["environment"]["provider"]["id"] == "test"
        session._on_viewer_change(1)
        assert session.state is RuntimeSessionState.CONNECTED
        session._on_viewer_change(0)
        assert session.state is RuntimeSessionState.READY
        status = session.status()
        assert status["state"] == "ready"
        assert status["guest_state"] == "booting"
        assert status["virtualization"] == "tcg"
    finally:
        session.stop()
    assert session.state is RuntimeSessionState.STOPPED
    assert backend.stopped == 1


def test_relay_descriptor_and_proxy_keep_the_nondefault_port(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(
        backend, "start",
        lambda: TunnelResult("http://127.0.0.1:16080", "127.0.0.1", 16080, True),
    )
    session = _fast_session(monkeypatch, backend)
    try:
        session.start()
        assert session._proxy.ready[2] == "127.0.0.1:16080"
        assert session._proxy.trust_forwarded_ip is False
        descriptor = json.loads(session.descriptor_json)
        assert descriptor["display"]["url"].startswith("http://127.0.0.1:16080/")
    finally:
        session.stop()


def test_qemu_watchdog_uses_process_liveness_not_qmp_responsiveness(monkeypatch):
    session = _fast_session(monkeypatch, FakeBackend())
    monkeypatch.setattr(qemu, "is_alive", lambda: False)
    monkeypatch.setattr(qemu, "process_alive", lambda: True)
    watchdog = session._build_watchdog()
    assert watchdog._services["qemu"].is_alive() is True


def test_failed_start_is_not_misreported_as_a_clean_stop(monkeypatch):
    backend = FakeBackend()
    session = _fast_session(monkeypatch, backend)
    monkeypatch.setattr(qemu, "start", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        session.start()
    assert session.state is RuntimeSessionState.FAILED
    assert session.status()["failure"]["message"] == "boom"


def test_failed_qemu_stop_cleans_services_without_claiming_a_clean_stop(monkeypatch):
    backend = FakeBackend()
    session = _fast_session(monkeypatch, backend)
    session.start()
    monkeypatch.setattr(qemu, "stop", lambda: (_ for _ in ()).throw(RuntimeError("still running")))
    monkeypatch.setattr(qemu, "process_alive", lambda: True)

    with pytest.raises(RuntimeError, match="still running"):
        session.stop()
    assert session.state is RuntimeSessionState.FAILED
    assert session.status()["failure"]["message"] == "still running"
    assert backend.stopped == 1
    assert session._proxy is None
    assert session._started is True


def test_running_operation_state_clears_expected_stop_after_failure(monkeypatch):
    session = _fast_session(monkeypatch, FakeBackend())
    session._expected_stop = True
    session._on_operation_state("running")
    assert session._expected_stop is False
    assert session.state is RuntimeSessionState.READY


def test_authproxy_reports_viewer_count_to_the_session_callback():
    changes = []
    proxy = AuthProxy(secret=generate_secret(), on_viewer_change=changes.append)
    left, right = socket.socketpair()
    other_left, other_right = socket.socketpair()
    try:
        proxy._register_pipe(left, right)
        proxy._register_pipe(other_left, other_right)
        proxy._unregister_pipe(left)
        proxy._unregister_pipe(other_left)
        assert changes == [1, 2, 1, 0]
    finally:
        for sock in (left, right, other_left, other_right):
            sock.close()


def _get(path, cookie=""):
    headers = {"Cookie": f"tek_session={cookie}"} if cookie else {}
    request = urllib.request.Request("http://127.0.0.1:6080" + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_status_endpoint_requires_cookie_and_returns_real_session_status():
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    proxy = AuthProxy(
        secret=secret,
        status_provider=lambda: {"state": "ready", "guest_state": "booting"},
    )
    proxy.start()
    proxy.mark_ready("s_STATUS", "{}", "status.example")
    try:
        assert _get("/tek/status")[0] == 401
        cookie = make_cookie_value(secret, "s_STATUS", int(time.time()) + 900)
        code, body = _get("/tek/status", cookie)
        assert code == 200
        assert body == {"state": "ready", "guest_state": "booting"}
    finally:
        proxy.stop()


def test_expiration_closes_existing_websocket_pipes():
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.mark_ready("s_EXPIRED", '{"expires_at":"2000-01-01T00:00:00Z"}', "expired.example")
    client, backend = socket.socketpair()
    client.settimeout(0.2)
    try:
        proxy._register_pipe(client, backend)
        assert proxy.expire_if_needed() is True
        try:
            assert client.recv(1) == b"", "the expired session's live pipe must be closed"
        except OSError:
            pass  # Windows reports an already-closed socket with WinError 10038.
    finally:
        client.close()
        backend.close()


def test_status_provider_failure_is_a_safe_500_not_a_dead_connection():
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    def broken():
        raise RuntimeError("sensitive implementation detail")
    proxy = AuthProxy(secret=secret, status_provider=broken)
    proxy.start()
    proxy.mark_ready("s_STATUS", "{}", "status.example")
    try:
        cookie = make_cookie_value(secret, "s_STATUS", int(time.time()) + 900)
        code, body = _get("/tek/status", cookie)
        assert code == 500
        assert body["code"] == "STATUS_ERROR"
        assert "sensitive" not in body["message"]
    finally:
        proxy.stop()


def test_expired_session_is_rejected_by_protected_routes():
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.start()
    proxy.mark_ready("s_EXPIRED", '{"expires_at":"2000-01-01T00:00:00Z"}', "expired.example")
    try:
        code, body = _get("/tek/status")
        assert code == 410
        assert body["code"] == "SESSION_ENDED"
    finally:
        proxy.stop()
