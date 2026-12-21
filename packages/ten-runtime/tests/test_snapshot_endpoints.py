"""Snapshot HTTP route: signed control over the real SnapshotManager dispatch."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import generate_secret, make_cookie_value
from tek_runtime.provision import sign_request
from tek_runtime.session import TekSession
from tek_runtime.snapshots import SnapshotManager
from tests.test_snapshots import FakeQemuImg

_PORT = 6080


def _post(body: bytes, headers: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{_PORT}/tek/snapshots", data=body, headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture()
def snap_proxy(monkeypatch, tmp_path):
    import tek_runtime.authproxy as ap

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(ap, "_PROXY_PORT", port)
    global _PORT
    _PORT = port
    base = tmp_path / "disk.qcow2"
    base.write_bytes(b"base")
    manager = SnapshotManager(base, runner=FakeQemuImg())
    dummy = SimpleNamespace(_snapshots=manager, _disk_path=str(base), _operations=None)
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.snapshot_handler = lambda payload: TekSession._handle_snapshot(dummy, payload)
    proxy.start()
    proxy.mark_ready("s_SNAP", "{}", "snap.example")
    yield secret, proxy, dummy
    proxy.stop()


def _headers(secret, body: bytes, *, cookie=True):
    ts = int(time.time())
    nonce = f"n-{time.time_ns()}"
    headers = {
        "Content-Type": "application/json",
        "X-TEN-Timestamp": str(ts),
        "X-TEN-Nonce": nonce,
        "X-TEN-Signature": sign_request(secret, ts, nonce, body),
        "Origin": "https://snap.example",
    }
    if cookie:
        value = make_cookie_value(secret, "s_SNAP", int(time.time()) + 900)
        headers["Cookie"] = f"tek_session={value}"
    return headers


def _call(secret, payload: dict):
    body = json.dumps(payload).encode()
    return _post(body, _headers(secret, body))


def test_create_list_restore_verify_over_http(snap_proxy):
    secret, _, dummy = snap_proxy
    code, entry = _call(secret, {"action": "create", "name": "clean", "description": "fresh"})
    assert code == 200
    assert entry["kind"] == "disk"

    code, listing = _call(secret, {"action": "list"})
    assert code == 200
    assert listing["active"] == "base"
    assert listing["snapshots"][0]["name"] == "clean"

    code, _ = _call(secret, {"action": "restore", "name": "clean"})
    assert code == 200
    assert dummy._disk_path.endswith("clean.qcow2")

    code, verified = _call(secret, {"action": "verify", "name": "clean"})
    assert code == 200 and verified["name"] == "clean"


def test_running_vm_conflict_is_409(snap_proxy):
    secret, _, dummy = snap_proxy
    dummy._snapshots._is_running = lambda: True
    code, payload = _call(secret, {"action": "create", "name": "clean"})
    assert code == 409
    assert payload["code"] == "SNAPSHOT_VM_RUNNING"


def test_missing_snapshot_is_404(snap_proxy):
    secret, _, _ = snap_proxy
    code, payload = _call(secret, {"action": "restore", "name": "missing"})
    assert code == 404
    assert payload["code"] == "SNAPSHOT_NOT_FOUND"


def test_unavailable_without_a_handler(snap_proxy):
    secret, proxy, _ = snap_proxy
    proxy.snapshot_handler = None
    code, payload = _call(secret, {"action": "list"})
    assert code == 501
    assert payload["code"] == "SNAPSHOTS_UNAVAILABLE"


def test_unknown_action_is_400(snap_proxy):
    secret, _, _ = snap_proxy
    code, payload = _call(secret, {"action": "explode"})
    assert code == 400
    assert payload["code"] == "UNKNOWN_ACTION"


def test_snapshots_require_a_signature(snap_proxy):
    secret, _, _ = snap_proxy
    body = json.dumps({"action": "list"}).encode()
    headers = _headers(secret, body)
    headers["X-TEN-Signature"] = "0" * 64
    code, payload = _post(body, headers)
    assert code == 401
