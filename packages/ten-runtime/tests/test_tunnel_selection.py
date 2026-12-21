from __future__ import annotations

import pytest

from tek_runtime.tunnels import (
    CloudflareTunnel,
    RelayTunnel,
    TunnelBackend,
    TunnelResult,
    create_backend,
)


def test_named_tunnel_backends_are_provider_independent():
    assert isinstance(create_backend("cloudflare"), CloudflareTunnel)
    assert isinstance(create_backend("relay"), RelayTunnel)


def test_unknown_tunnel_backend_has_an_actionable_error():
    with pytest.raises(ValueError) as exc:
        create_backend("ssh-tunnel")
    assert "cloudflare" in str(exc.value)
    assert "relay" in str(exc.value)


def test_session_accepts_a_tunnel_backend_without_changing_its_vm_contract():
    from tek_runtime.crypto import generate_secret
    from tek_runtime.session import TekSession

    class Backend(TunnelBackend):
        def start(self):
            return TunnelResult("https://tunnel.example", "tunnel.example", 443, False)
        def stop(self):
            pass
        def is_alive(self):
            return True

    backend = Backend()
    session = TekSession(secret=generate_secret(), tunnel_backend=backend)
    assert session.tunnel_backend is backend
