"""Controller provisioning client: signature parity and error mapping."""
from __future__ import annotations

import json

import pytest

from tek_controller import connect
from tek_controller.connect import ConnectError, provision_guest
from tek_controller.crypto import generate_secret, sign_request
from tek_runtime.provision import verify_request


def test_controller_signature_is_accepted_by_the_runtime():
    secret = generate_secret()
    body = b'{"alpine":true}'
    import time
    ts = int(time.time())
    signature = sign_request(secret, ts, "nonce-12345", body)
    assert verify_request(secret, ts, "nonce-12345", body, signature)
    assert not verify_request(generate_secret(), ts, "nonce-12345", body, signature)


def test_provision_guest_sends_signed_canonical_body(monkeypatch):
    secret = generate_secret()
    captured = {}

    def fake(secret_arg, host, cookie, path, **kwargs):
        captured.update(host=host, cookie=cookie, path=path, **kwargs)
        return {"state": "provisioning", "guest": "Alpine"}

    monkeypatch.setattr(connect, "_authenticated_request", fake)
    payload = {"iso_url": "https://example.com/os.iso", "name": "Test"}
    result = provision_guest(secret, "session.example", "cookie-value", payload)

    assert result["state"] == "provisioning"
    assert captured["path"] == "/tek/provision"
    assert captured["host"] == "session.example"
    body = captured["body"]
    assert json.loads(body) == payload
    # Canonical form: sorted keys, no whitespace — the HMAC covers these bytes.
    assert body == json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    headers = captured["extra_headers"]
    ts = int(headers["X-TEN-Timestamp"])
    assert verify_request(secret, ts, headers["X-TEN-Nonce"], body, headers["X-TEN-Signature"])


def test_nonces_are_unique_per_request(monkeypatch):
    secret = generate_secret()
    seen = []

    def fake(*args, **kwargs):
        seen.append(kwargs["extra_headers"]["X-TEN-Nonce"])
        return {"state": "provisioning"}

    monkeypatch.setattr(connect, "_authenticated_request", fake)
    for _ in range(3):
        provision_guest(secret, "h.example", "c", {"alpine": True})
    assert len(set(seen)) == 3
    assert all(8 <= len(n) <= 64 for n in seen)


def test_conflict_is_surfaced_with_the_runtime_code(monkeypatch):
    def fake(*args, **kwargs):
        raise ConnectError("ALREADY_PROVISIONED", "A guest configuration was already accepted.")

    monkeypatch.setattr(connect, "_authenticated_request", fake)
    with pytest.raises(ConnectError) as exc:
        provision_guest(generate_secret(), "h.example", "c", {"alpine": True})
    assert exc.value.code == "ALREADY_PROVISIONED"
