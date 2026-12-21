"""frpc configuration: TLS enabled, CA pinning, no TOML nesting mistakes."""
from __future__ import annotations

import base64
import os

import pytest

from tek_runtime import relay_client as rc


CA_PEM = b"-----BEGIN CERTIFICATE-----\nMIIBfakefakefake\n-----END CERTIFICATE-----\n"


@pytest.fixture(autouse=True)
def clean_state(monkeypatch, tmp_path):
    monkeypatch.setattr(rc, "_PROC", None)
    monkeypatch.setattr(rc, "_CONFIG_FILE", None)
    monkeypatch.setattr(rc, "_CA_FILE", None)
    for name in ("TEN_RELAY_CA_PEM", "TEK_RELAY_CA_PEM",
                 "TEN_RELAY_TLS_SERVER_NAME", "TEK_RELAY_TLS_SERVER_NAME"):
        monkeypatch.delenv(name, raising=False)


def test_tls_enabled_without_ca_for_legacy_controllers():
    path = rc._write_config("relay.example", 7000, "token")
    try:
        text = open(path).read()
        assert "transport.tls.enable = true" in text
        assert "trustedCaFile" not in text
        # transport keys must not be nested under [auth]
        assert text.index("transport.tls.enable") < text.index("[auth]")
    finally:
        os.remove(path)


def test_ca_pinning_written_when_env_present(monkeypatch):
    monkeypatch.setenv("TEN_RELAY_CA_PEM", base64.b64encode(CA_PEM).decode())
    monkeypatch.setenv("TEN_RELAY_TLS_SERVER_NAME", "ten-relay.local")
    ca_path, server_name = rc._write_tls_ca()
    assert ca_path and os.path.exists(ca_path)
    assert open(ca_path, "rb").read() == CA_PEM
    assert server_name == "ten-relay.local"
    if os.name != "nt":
        assert (os.stat(ca_path).st_mode & 0o777) == 0o600
    config = rc._write_config("relay.example", 7000, "token", ca_path=ca_path,
                              server_name=server_name)
    text = open(config).read()
    assert f'transport.tls.trustedCaFile = "{ca_path}"' in text
    assert 'transport.tls.serverName = "ten-relay.local"' in text
    assert text.index("transport.tls.enable") < text.index("[auth]")
    rc._CONFIG_FILE = config   # as start() would register it
    rc.stop()
    assert not os.path.exists(ca_path)
    assert not os.path.exists(config)


def test_invalid_ca_is_rejected(monkeypatch):
    monkeypatch.setenv("TEN_RELAY_CA_PEM", "not base64!!!")
    with pytest.raises(RuntimeError, match="base64"):
        rc._write_tls_ca()


def test_non_certificate_payload_is_rejected(monkeypatch):
    monkeypatch.setenv("TEN_RELAY_CA_PEM", base64.b64encode(b"hello").decode())
    with pytest.raises(RuntimeError, match="PEM"):
        rc._write_tls_ca()


def test_stop_without_ca_is_safe():
    rc.stop()
    assert rc._CA_FILE is None
