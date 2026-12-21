"""HTTP disk-upload routes: signed, resumable, and never bootable when partial."""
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
from tek_runtime.disk_upload import DiskStore
from tek_runtime.provision import sign_request

_PORT = 6080


def _post(path, body: bytes, headers: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{_PORT}" + path, data=body, headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture()
def disk_proxy(monkeypatch, tmp_path):
    import tek_runtime.authproxy as ap

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(ap, "_PROXY_PORT", port)
    global _PORT
    _PORT = port
    monkeypatch.setattr("tek_runtime.disk_upload.validate", lambda path: {"format": "qcow2"})
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.disk_store = DiskStore(tmp_path / "store")
    proxy.start()
    proxy.mark_ready("s_DISK", "{}", "disk.example")
    yield secret, proxy
    proxy.stop()


def _headers(secret, body: bytes, *, cookie=True, nonce=None, content_type="application/json"):
    ts = int(time.time())
    nonce = nonce or f"n-{time.time_ns()}"
    headers = {
        "Content-Type": content_type,
        "X-TEN-Timestamp": str(ts),
        "X-TEN-Nonce": nonce,
        "X-TEN-Signature": sign_request(secret, ts, nonce, body),
        "Origin": "https://disk.example",
    }
    if cookie:
        value = make_cookie_value(secret, "s_DISK", int(time.time()) + 900)
        headers["Cookie"] = f"tek_session={value}"
    return headers


def _begin(secret, name="disk.qcow2", size=100, digest=None):
    body = json.dumps({
        "action": "begin", "name": name, "size_bytes": size,
        "sha256": digest or hashlib.sha256(b"x" * size).hexdigest(),
    }).encode()
    return _post("/tek/disk", body, _headers(secret, body))


def _chunk(secret, upload_id, offset, data: bytes):
    headers = _headers(secret, data, content_type="application/octet-stream")
    headers["X-TEN-Upload"] = upload_id
    headers["X-TEN-Offset"] = str(offset)
    return _post("/tek/disk/chunk", data, headers)


def test_full_upload_over_http(disk_proxy):
    secret, proxy = disk_proxy
    payload = b"x" * 100
    digest = hashlib.sha256(payload).hexdigest()
    code, begin = _begin(secret, digest=digest)
    assert code == 200
    assert begin["offset"] == 0

    code, first = _chunk(secret, begin["upload_id"], 0, payload[:40])
    assert code == 200 and first["offset"] == 40
    code, second = _chunk(secret, begin["upload_id"], 40, payload[40:])
    assert code == 200 and second["offset"] == 100

    body = json.dumps({"action": "complete", "upload_id": begin["upload_id"]}).encode()
    code, done = _post("/tek/disk", body, _headers(secret, body))
    assert code == 200
    assert done["disk_id"].startswith("d_")
    assert proxy.disk_store.path_for(done["disk_id"]).read_bytes() == payload


def test_upload_requires_a_signature(disk_proxy):
    secret, _ = disk_proxy
    body = json.dumps({"action": "begin", "name": "d.qcow2", "size_bytes": 4,
                       "sha256": hashlib.sha256(b"abcd").hexdigest()}).encode()
    headers = _headers(secret, body)
    headers["X-TEN-Signature"] = "0" * 64
    code, payload = _post("/tek/disk", body, headers)
    assert code == 401
    assert payload["code"] == "AUTH_FAILED"


def test_upload_requires_a_cookie(disk_proxy):
    secret, _ = disk_proxy
    body = json.dumps({"action": "begin", "name": "d.qcow2", "size_bytes": 4,
                       "sha256": hashlib.sha256(b"abcd").hexdigest()}).encode()
    code, _ = _post("/tek/disk", body, _headers(secret, body, cookie=False))
    assert code == 401


def test_upload_unavailable_without_a_store(disk_proxy):
    secret, proxy = disk_proxy
    proxy.disk_store = None
    body = json.dumps({"action": "begin", "name": "d.qcow2", "size_bytes": 4,
                       "sha256": hashlib.sha256(b"abcd").hexdigest()}).encode()
    code, payload = _post("/tek/disk", body, _headers(secret, body))
    assert code == 501
    assert payload["code"] == "DISK_UPLOAD_UNAVAILABLE"


def test_offset_mismatch_reports_the_server_offset(disk_proxy):
    secret, _ = disk_proxy
    payload = b"x" * 100
    digest = hashlib.sha256(payload).hexdigest()
    _, begin = _begin(secret, digest=digest)
    _chunk(secret, begin["upload_id"], 0, payload[:30])
    code, mismatch = _chunk(secret, begin["upload_id"], 0, payload[:10])
    assert code == 409
    assert mismatch["code"] == "OFFSET_MISMATCH"
    assert mismatch["offset"] == 30


def test_chunk_over_the_cap_is_rejected(disk_proxy, monkeypatch):
    import tek_runtime.authproxy as ap

    monkeypatch.setattr(ap, "MAX_CHUNK_BYTES", 16)
    secret, _ = disk_proxy
    code, payload = _chunk(secret, "u_whatever", 0, b"z" * 32)
    assert code == 400
    assert payload["code"] == "BAD_REQUEST"


def test_hash_mismatch_is_rejected_over_http(disk_proxy):
    secret, _ = disk_proxy
    payload = b"x" * 100
    _, begin = _begin(secret, digest=hashlib.sha256(b"other").hexdigest())
    _chunk(secret, begin["upload_id"], 0, payload)
    body = json.dumps({"action": "complete", "upload_id": begin["upload_id"]}).encode()
    code, result = _post("/tek/disk", body, _headers(secret, body))
    assert code == 400
    assert result["code"] == "HASH_MISMATCH"


def test_unknown_action_is_rejected(disk_proxy):
    secret, _ = disk_proxy
    body = json.dumps({"action": "delete_everything"}).encode()
    code, payload = _post("/tek/disk", body, _headers(secret, body))
    assert code == 400
    assert payload["code"] == "UNKNOWN_ACTION"
