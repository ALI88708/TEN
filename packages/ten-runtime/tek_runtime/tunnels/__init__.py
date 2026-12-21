"""Tunnel backends — Cloudflare Quick Tunnel and User-Owned Relay."""
from .base import TunnelBackend, TunnelResult
from .cloudflare import CloudflareTunnel
from .relay import RelayTunnel


def create_backend(name: str) -> TunnelBackend:
    """Create a tunnel by mechanism, never by compute-provider name."""
    normalized = name.strip().lower()
    if normalized == "cloudflare":
        return CloudflareTunnel()
    if normalized == "relay":
        return RelayTunnel()
    raise ValueError(
        f"Unknown tunnel backend {name!r}; supported backends are 'cloudflare' and 'relay'."
    )


__all__ = [
    "TunnelBackend", "TunnelResult", "CloudflareTunnel", "RelayTunnel", "create_backend",
]
