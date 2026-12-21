"""Signed /tek/apikey route: status, recovery sync, rotation, grace expiry."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from tek_runtime.apikey import KeyManager, decode_key, encode_key
from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import generate_secret, make_cookie_value
from tek_runtime.provision import sign_request
from tek_runtime.secret_store import FileSecretStore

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


def _headers(secret: bytes, body: bytes, *, nonce=None, cookie: bool = True):
    ts = int(time.time())
    nonce = nonce or f"n-{time.time_ns()}"
    headers = {
        "Content-Type": "application/json",
        "X-TEN-Timestamp": str(ts),
        "X-TEN-Nonce": nonce,
        "X-TEN-Signature": sign_request(secret, ts, nonce, body),
        "Origin": "https://key.example",
    }
    if cookie:
        headers["Cookie"] = "tek_session=" + make_cookie_value(
            secret, "s_KEY", int(time.time()) + 900,
        )
    return headers


def call(secret: bytes, action: str, **kwargs):
    body = json.dumps({"action": action}).encode()
    return _post("/tek/apikey", body, _headers(secret, body, **kwargs))


@pytest.fixture()
def keyring_proxy(monkeypatch, tmp_path):
    import tek_runtime.authproxy as ap

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(ap, "_PROXY_PORT", port)
    global _PORT
    _PORT = port
    manager = KeyManager(FileSecretStore(tmp_path / ".env"))
    record, _ = manager.ensure()
    proxy = AuthProxy(secret=record.key, key_manager=manager)
    proxy.start()
    proxy.mark_ready("s_KEY", "{}", "key.example")
    yield manager, proxy
    proxy.stop()


def test_status_reports_metadata_without_key_material(keyring_proxy):
    manager, _ = keyring_proxy
    code, payload = call(manager.record.key, "status")
    assert code == 200
    assert payload["runtime_id"] == manager.record.runtime_id
    assert payload["key_version"] == 1
    assert "secret" not in payload
    assert encode_key(manager.record.key) not in json.dumps(payload)
    assert payload["authenticated_with"] == "current"


def test_rotate_installs_a_new_key_and_accepts_the_old_one_in_grace(keyring_proxy):
    manager, _ = keyring_proxy
    old = manager.record.key
    code, payload = call(old, "rotate")
    assert code == 200
    new = decode_key(payload["secret"])
    assert new != old
    assert payload["key_version"] == 2
    assert payload["expires_at"] > payload["created_at"]
    assert manager.record.key == new
    assert call(new, "status")[0] == 200
    code, previous = call(old, "status")
    assert code == 200 and previous["authenticated_with"] == "previous"


def test_old_key_is_rejected_once_grace_closes(keyring_proxy):
    manager, _ = keyring_proxy
    old = manager.record.key
    _, payload = call(old, "rotate")
    new = decode_key(payload["secret"])
    manager.record.grace_until = time.time() - 1  # grace has closed
    code, failure = call(old, "status")
    assert code == 401
    assert encode_key(old) not in json.dumps(failure)
    assert call(new, "status")[0] == 200


def test_sync_recovers_the_new_key_after_a_dropped_rotation(keyring_proxy):
    manager, _ = keyring_proxy
    old = manager.record.key
    _, payload = call(old, "rotate")
    new = decode_key(payload["secret"])
    # Simulated packet loss: the Controller only has the old key.
    code, recovered = call(old, "sync")
    assert code == 200
    assert recovered["authenticated_with"] == "previous"
    assert decode_key(recovered["secret"]) == new


def test_sync_is_dead_after_grace(keyring_proxy):
    manager, _ = keyring_proxy
    old = manager.record.key
    call(old, "rotate")
    manager.record.grace_until = time.time() - 1
    assert call(old, "sync")[0] == 401


def test_wrong_or_foreign_keys_are_rejected(keyring_proxy):
    manager, _ = keyring_proxy
    assert call(generate_secret(), "status")[0] == 401
    other = KeyManager(FileSecretStore(manager.store.path.parent / "other" / ".env"))
    other.ensure()
    assert call(other.record.key, "status")[0] == 401


def test_replayed_rotation_nonce_is_rejected(keyring_proxy):
    manager, _ = keyring_proxy
    body = json.dumps({"action": "rotate"}).encode()
    headers = _headers(manager.record.key, body, nonce="fixed-nonce")
    assert _post("/tek/apikey", body, headers)[0] == 200
    code, payload = _post("/tek/apikey", body, headers)
    assert code == 409 and payload["code"] == "REPLAYED"


def test_legacy_runtime_without_a_key_manager(monkeypatch):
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
    proxy.mark_ready("s_KEY", "{}", "key.example")
    try:
        code, payload = call(secret, "status")
        assert code == 501 and payload["code"] == "API_KEY_UNAVAILABLE"
        # The message must name the cause and the fix (restart without the
        # env var), not just say "legacy".
        assert "TEN_SESSION_SECRET" in payload["message"]
        assert "Restart" in payload["message"]
    finally:
        proxy.stop()


def test_rotation_persists_the_new_key_for_the_next_boot(keyring_proxy):
    manager, _ = keyring_proxy
    _, payload = call(manager.record.key, "rotate")
    reloaded = KeyManager(FileSecretStore(manager.store.path))
    record, created = reloaded.ensure()
    assert created is False
    assert encode_key(record.key) == payload["secret"]
    assert record.key_version == 2
