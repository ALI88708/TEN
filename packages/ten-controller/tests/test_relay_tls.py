"""Per-session relay TLS identity and frps configuration."""
from __future__ import annotations

import base64
import os

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from tek_controller.crypto import generate_secret
from tek_controller.relay.manager import RelayManager, RelayStatus
from tek_controller.relay.tls import generate_session_tls


@pytest.fixture()
def material(tmp_path):
    mat = generate_session_tls(tmp_path / "tls", host="203.0.113.10")
    yield mat
    mat.cleanup()


def test_ca_and_server_certificate_are_consistent(material):
    ca = x509.load_pem_x509_certificate(material.ca_path.read_bytes())
    server = x509.load_pem_x509_certificate(material.cert_path.read_bytes())
    assert server.issuer == ca.subject
    # The CA really signed the server certificate.
    ca.public_key().verify(
        server.signature,
        server.tbs_certificate_bytes,
        padding.PKCS1v15(),
        server.signature_hash_algorithm,
    )
    san = server.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "ten-relay.local" in san.get_values_for_type(x509.DNSName)
    assert san.get_values_for_type(x509.IPAddress)
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True


def test_ca_export_is_base64_of_the_pem(material):
    decoded = base64.b64decode(material.ca_base64())
    assert decoded == material.ca_path.read_bytes()
    assert b"BEGIN CERTIFICATE" in decoded


def test_key_files_are_private(material):
    if os.name != "nt":
        assert (os.stat(material.key_path).st_mode & 0o777) == 0o600
    assert b"PRIVATE KEY" in material.key_path.read_bytes()


def test_cleanup_removes_everything(material):
    directory = material.directory
    material.cleanup()
    assert not directory.exists()


def test_frps_config_forces_tls_with_session_identity(material):
    manager = RelayManager(secret=generate_secret())
    manager._tls = material
    path = manager._write_config()
    try:
        text = open(path).read()
        assert "[transport.tls]" in text
        assert "force = true" in text
        assert material.cert_path.as_posix() in text
        assert material.key_path.as_posix() in text
        assert 'method = "token"' in text
    finally:
        os.remove(path)
        manager.stop()


def test_frpc_env_carries_ca_and_server_name(material):
    manager = RelayManager(secret=generate_secret())
    manager._tls = material
    env = manager._build_frpc_env("203.0.113.10")
    assert env["TEN_RELAY_HOST"] == "203.0.113.10"
    assert env["TEK_RELAY_HOST"] == "203.0.113.10"
    assert base64.b64decode(env["TEN_RELAY_CA_PEM"]) == material.ca_path.read_bytes()
    assert env["TEN_RELAY_CA_PEM"] == env["TEK_RELAY_CA_PEM"]
    assert env["TEN_RELAY_TLS_SERVER_NAME"] == "ten-relay.local"
    assert env["TEN_RELAY_TLS_SERVER_NAME"] == env["TEK_RELAY_TLS_SERVER_NAME"]
    # The session token is present, but no private key ever leaves this machine.
    assert "PRIVATE KEY" not in str(env)


def test_env_without_tls_is_legacy_compatible():
    manager = RelayManager(secret=generate_secret())
    env = manager._build_frpc_env("203.0.113.10")
    assert "TEN_RELAY_CA_PEM" not in env
    assert env["TEN_RELAY_TOKEN"] == env["TEK_RELAY_TOKEN"]


def test_stop_cleans_tls_material(material):
    manager = RelayManager(secret=generate_secret())
    manager._tls = material
    directory = material.directory
    manager.stop()
    assert manager._tls is None
    assert not directory.exists()
    assert manager.status().status is RelayStatus.STOPPED
