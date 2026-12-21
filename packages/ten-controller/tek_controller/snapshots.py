"""Controller client for the runtime's signed disk-snapshot route."""
from __future__ import annotations

import json

from .qcow2_upload import _default_transport as _signed_transport


def snapshot_action(
    secret: bytes,
    host: str,
    cookie,
    action: str,
    *,
    scheme: str = "https",
    timeout_s: float = 120,
    transport=None,
    **fields,
) -> dict:
    """One signed snapshot action; cookie may be a callable for long operations."""
    body = json.dumps({"action": action, **fields}).encode()
    post = transport or _signed_transport(secret, host, cookie, scheme, timeout_s)
    return post("/tek/snapshots", body, "application/json")
