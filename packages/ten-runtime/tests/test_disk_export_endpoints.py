"""HTTP route for downloading exported QCOW2 disks: signed and bounded."""
from __future__ import annotations

import hashlib
import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import generate_secret, make_cookie_value
from tek_runtime.disk_export import ExportStore
from tek_runtime.provision import sign_request

NAME = "ten-export-op7.qcow2"
PAYLOAD = b"QFI\xfb" + bytes(range(200))
_PORT = 6081


def _post(path, body: bytes, headers: dict):
    request = urllib.request.Request(
        f"http://127.0.0.1:{_PORT}" + path, data=body, headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def _headers(secret, body: bytes, *, sid: str = "s_EXPORT") -> dict:
    ts = int(time.time())
    nonce = f"n-{time.time_ns()}"
    value = make_cookie_value(secret, sid, int(time.time()) + 900)
    return {
        "Content-Type": "application/json",
        "X-TEN-Timestamp": str(ts),
        "X-TEN-Nonce": nonce,
        "X-TEN-Signature": sign_request(secret, ts, nonce, body),
        "Origin": "https://export.example",
        "Cookie": f"tek_session={value}",
    }


def _action(secret, payload: dict, *, sid: str = "s_EXPORT"):
    body = json.dumps(payload).encode()
    return _post("/tek/disk/export", body, _headers(secret, body, sid=sid))


@pytest.fixture()
def export_proxy(monkeypatch, tmp_path):
    import tek_runtime.authproxy as ap

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(ap, "_PROXY_PORT", port)
    global _PORT
    _PORT = port
    exports = tmp_path / "exports"
    exports.mkdir()
    (exports / NAME).write_bytes(PAYLOAD)
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.export_store = ExportStore(exports)
    proxy.start()
    proxy.mark_ready("s_EXPORT", "{}", "export.example")
    yield secret, proxy
    proxy.stop()


def test_list_reports_exports_with_their_hash(export_proxy):
    secret, _ = export_proxy
    code, headers, raw = _action(secret, {"action": "list"})
    assert code == 200
    payload = json.loads(raw)
    assert payload["exports"][0]["export_id"] == NAME
    assert payload["exports"][0]["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()


def test_read_streams_the_requested_range(export_proxy):
    secret, _ = export_proxy
    code, headers, raw = _action(
        secret, {"action": "read", "export_id": NAME, "offset": 0, "length": 10},
    )
    assert code == 200
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["X-TEN-Offset"] == "0"
    assert headers["X-TEN-More"] == "1"
    assert raw == PAYLOAD[:10]

    code, headers, raw = _action(
        secret, {"action": "read", "export_id": NAME,
                 "offset": len(PAYLOAD) - 5, "length": 10},
    )
    assert code == 200
    assert headers["X-TEN-More"] == "0"
    assert raw == PAYLOAD[-5:]


def test_unknown_export_is_404_and_bad_range_is_400(export_proxy):
    secret, _ = export_proxy
    code, _, raw = _action(
        secret, {"action": "read", "export_id": "ten-export-missing.qcow2",
                 "offset": 0, "length": 4},
    )
    assert code == 404
    assert json.loads(raw)["code"] == "EXPORT_NOT_FOUND"

    code, _, raw = _action(
        secret, {"action": "read", "export_id": NAME, "offset": 10_000, "length": 4},
    )
    assert code == 400
    assert json.loads(raw)["code"] == "BAD_RANGE"


def test_export_route_requires_a_valid_signature(export_proxy):
    secret, _ = export_proxy
    body = json.dumps({"action": "list"}).encode()
    headers = _headers(secret, body)
    headers["X-TEN-Signature"] = "0" * 64
    code, _, raw = _post("/tek/disk/export", body, headers)
    assert code == 401
    assert json.loads(raw)["code"] == "AUTH_FAILED"


def test_route_is_unavailable_when_the_session_has_no_export_store(monkeypatch, tmp_path):
    import tek_runtime.authproxy as ap

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(ap, "_PROXY_PORT", port)
    global _PORT
    _PORT = port
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.start()
    proxy.mark_ready("s_NOEXPORT", "{}", "export.example")
    try:
        code, _, raw = _action(secret, {"action": "list"}, sid="s_NOEXPORT")
        assert code == 501
        assert json.loads(raw)["code"] == "EXPORTS_UNAVAILABLE"
    finally:
        proxy.stop()
