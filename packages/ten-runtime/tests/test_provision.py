"""Signed, one-time guest provisioning from the Controller."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import generate_secret, make_cookie_value
from tek_runtime.provision import (
    ProvisionError,
    guest_config_from_payload,
    sign_request,
    verify_request,
)


# ---------------------------------------------------------------------------
# Signature scheme (must match the Controller implementation byte for byte)
# ---------------------------------------------------------------------------

class TestRequestSigning:
    def test_roundtrip(self):
        secret = generate_secret()
        body = b'{"iso_url":"https://example.com/a.iso"}'
        ts = int(time.time())
        sig = sign_request(secret, ts, "nonce-123", body)
        assert verify_request(secret, ts, "nonce-123", body, sig)

    def test_wrong_secret_rejected(self):
        body = b"{}"
        ts = int(time.time())
        sig = sign_request(generate_secret(), ts, "nonce-123", body)
        assert not verify_request(generate_secret(), ts, "nonce-123", body, sig)

    def test_tampered_body_rejected(self):
        secret = generate_secret()
        ts = int(time.time())
        sig = sign_request(secret, ts, "nonce-123", b"{}")
        assert not verify_request(secret, ts, "nonce-123", b'{"x":1}', sig)

    def test_expired_timestamp_rejected(self):
        secret = generate_secret()
        body = b"{}"
        sig = sign_request(secret, 1000, "nonce-123", body)
        assert not verify_request(secret, 1000, "nonce-123", body, sig, now=1000 + 301)
        assert verify_request(secret, 1000, "nonce-123", body, sig, now=1000 + 299)

    @pytest.mark.parametrize("bad", ["", "short", "has space", "x" * 65])
    def test_bad_nonce_rejected(self, bad):
        secret = generate_secret()
        sig = sign_request(secret, 1000, "nonce-123", b"{}")
        assert not verify_request(secret, 1000, bad, b"{}", sig, now=1000)

    def test_signature_bound_to_nonce_and_timestamp(self):
        secret = generate_secret()
        sig = sign_request(secret, 1000, "nonce-123", b"{}")
        assert not verify_request(secret, 1001, "nonce-123", b"{}", sig, now=1000)
        assert not verify_request(secret, 1000, "nonce-456", b"{}", sig, now=1000)


# ---------------------------------------------------------------------------
# Payload -> GuestConfig (strict whitelist, no raw QEMU, no PCI ids)
# ---------------------------------------------------------------------------

class TestPayloadValidation:
    def test_minimal_https_payload(self):
        guest = guest_config_from_payload({"iso_url": "https://example.com/os.iso"})
        assert guest.iso.url == "https://example.com/os.iso"
        assert guest.network == "sentry"
        assert guest.gpu == "auto"
        assert guest.tuning == "balanced"
        assert guest.sandbox is True

    def test_alpine_shorthand(self):
        guest = guest_config_from_payload({"alpine": True})
        assert guest.iso.url == "alpine"

    def test_disk_id_boots_without_an_iso(self):
        guest = guest_config_from_payload({"disk_id": "d_abc123", "name": "My disk"})
        assert guest.iso is None
        assert guest.disk_size_gb == 0

    def test_disk_id_and_iso_are_mutually_exclusive(self):
        with pytest.raises(ProvisionError) as exc:
            guest_config_from_payload({"disk_id": "d_abc", "iso_url": "https://e.com/a.iso"})
        assert exc.value.code == "BAD_PAYLOAD"

    def test_disk_id_must_be_text(self):
        with pytest.raises(ProvisionError) as exc:
            guest_config_from_payload({"disk_id": 42})
        assert exc.value.code == "BAD_VALUE"

    def test_full_payload(self):
        guest = guest_config_from_payload({
            "iso_url": "https://example.com/win.iso",
            "name": "Windows 11",
            "sha256": "a" * 64,
            "disk_gb": 64,
            "ram_mb": 8192,
            "vcpu": 4,
            "firmware": "uefi",
            "machine": "q35",
            "boot_order": "dc",
            "gpu": "passthrough-compute",
            "tuning": "performance",
            "tpm": True,
            "secure_boot": True,
        })
        assert guest.display_name == "Windows 11"
        assert guest.disk_size_gb == 64
        assert guest.ram_mb == 8192
        assert guest.vcpu == 4
        assert guest.firmware == "uefi"
        assert guest.machine == "q35"
        assert guest.gpu == "passthrough-compute"
        assert guest.tuning == "performance"
        assert guest.tpm and guest.secure_boot

    @pytest.mark.parametrize("field", [
        "extra_qemu_args", "qemu_args", "args", "pci_id", "gpu_pci",
        "host_device", "command", "shell", "disk_path", "path",
    ])
    def test_dangerous_or_unknown_fields_rejected(self, field):
        with pytest.raises(ProvisionError) as exc:
            guest_config_from_payload({"iso_url": "https://e.com/a.iso", field: "x"})
        assert exc.value.code == "UNKNOWN_FIELD"

    def test_http_requires_checksum(self):
        with pytest.raises(ProvisionError) as exc:
            guest_config_from_payload({"iso_url": "http://example.com/a.iso"})
        assert exc.value.code == "INSECURE_URL"
        guest = guest_config_from_payload({
            "iso_url": "http://example.com/a.iso", "sha256": "b" * 64,
        })
        assert guest.iso.sha256 == "b" * 64

    @pytest.mark.parametrize("url", [
        "ftp://example.com/a.iso",
        "file:///etc/passwd",
        "https://user:pw@example.com/a.iso",
        "not-a-url",
        "",
    ])
    def test_bad_urls_rejected(self, url):
        with pytest.raises(ProvisionError):
            guest_config_from_payload({"iso_url": url})

    def test_missing_iso_source(self):
        with pytest.raises(ProvisionError) as exc:
            guest_config_from_payload({"name": "nothing"})
        assert exc.value.code == "ISO_REQUIRED"

    @pytest.mark.parametrize("payload", [
        {"gpu": "quantum"},
        {"tuning": "ludicrous"},
        {"firmware": "bios2"},
        {"machine": "q36"},
        {"network": "host"},
        {"boot_order": "zz"},
        {"sha256": "not-hex"},
        {"disk_gb": -1},
        {"disk_gb": 100000},
        {"ram_mb": 1},
        {"vcpu": 0},
        {"vcpu": 4096},
        {"tpm": "yes"},
        {"name": "x" * 200},
    ])
    def test_invalid_values_rejected(self, payload):
        with pytest.raises(ProvisionError):
            guest_config_from_payload({"iso_url": "https://e.com/a.iso", **payload})

    def test_payload_must_be_object(self):
        with pytest.raises(ProvisionError):
            guest_config_from_payload(["not", "a", "dict"])


# ---------------------------------------------------------------------------
# HTTP route: cookie + signature + replay protection + one-shot semantics
# ---------------------------------------------------------------------------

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
def provision_proxy(monkeypatch):
    # A dedicated free port: other tests' proxies on 6080 must never answer
    # these requests (cross-test server leaks cause flaky 403s).
    import tek_runtime.authproxy as ap

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(ap, "_PROXY_PORT", port)
    global _PORT
    _PORT = port
    secret = generate_secret()
    calls = []
    proxy = AuthProxy(secret=secret)
    proxy.provision_handler = lambda payload: calls.append(payload) or {"state": "provisioning"}
    proxy.start()
    proxy.mark_ready("s_PROV", "{}", "prov.example")
    yield secret, proxy, calls
    proxy.stop()


def _signed_headers(secret, body: bytes, *, cookie: bool = True, ts=None, nonce="nonce-0001"):
    ts = ts or int(time.time())
    headers = {
        "Content-Type": "application/json",
        "X-TEN-Timestamp": str(ts),
        "X-TEN-Nonce": nonce,
        "X-TEN-Signature": sign_request(secret, ts, nonce, body),
        "Origin": "https://prov.example",
    }
    if cookie:
        value = make_cookie_value(secret, "s_PROV", int(time.time()) + 900)
        headers["Cookie"] = f"tek_session={value}"
    return headers


def test_provision_route_accepts_signed_request(provision_proxy):
    secret, proxy, calls = provision_proxy
    body = json.dumps({"iso_url": "https://example.com/os.iso"}).encode()
    code, payload = _post("/tek/provision", body, _signed_headers(secret, body))
    assert code == 202
    assert payload["state"] == "provisioning"
    assert calls == [{"iso_url": "https://example.com/os.iso"}]


def test_replayed_nonce_is_rejected(provision_proxy):
    secret, proxy, calls = provision_proxy
    body = b'{"iso_url":"https://example.com/os.iso"}'
    assert _post("/tek/provision", body, _signed_headers(secret, body))[0] == 202
    code, payload = _post("/tek/provision", body, _signed_headers(secret, body))
    assert code == 409
    assert payload["code"] == "REPLAYED"
    assert len(calls) == 1


def test_bad_signature_is_rejected(provision_proxy):
    secret, proxy, calls = provision_proxy
    body = b'{"iso_url":"https://example.com/os.iso"}'
    headers = _signed_headers(generate_secret(), body)  # wrong secret
    code, payload = _post("/tek/provision", body, headers)
    assert code == 401
    assert calls == []


def test_cookie_is_required(provision_proxy):
    secret, proxy, calls = provision_proxy
    body = b'{"iso_url":"https://example.com/os.iso"}'
    code, payload = _post("/tek/provision", body, _signed_headers(secret, body, cookie=False))
    assert code == 401
    assert calls == []


def test_oversized_body_is_rejected(provision_proxy):
    secret, proxy, calls = provision_proxy
    body = b'{"iso_url":"https://example.com/os.iso","pad":"' + b"x" * 20000 + b'"}'
    headers = _signed_headers(secret, body)
    code, payload = _post("/tek/provision", body, headers)
    assert code == 400
    assert calls == []


def test_handler_error_is_sanitized(provision_proxy):
    secret, proxy, calls = provision_proxy

    def boom(payload):
        raise ProvisionError("ALREADY_PROVISIONED", "A guest was already provisioned.")

    proxy.provision_handler = boom
    body = b'{"iso_url":"https://example.com/os.iso"}'
    code, payload = _post("/tek/provision", body, _signed_headers(secret, body))
    assert code == 409
    assert payload["code"] == "ALREADY_PROVISIONED"


def test_unavailable_without_handler(provision_proxy):
    secret, proxy, calls = provision_proxy
    proxy.provision_handler = None
    body = b'{"iso_url":"https://example.com/os.iso"}'
    code, payload = _post("/tek/provision", body, _signed_headers(secret, body))
    assert code == 501
    assert payload["code"] == "PROVISION_UNAVAILABLE"
