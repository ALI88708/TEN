"""Upload a local QCOW2 to the runtime over the signed disk channel.

Every request carries the same HMAC(timestamp + single-use nonce + body) scheme
as provisioning. The upload is resumable: after any failure the client re-asks
the runtime for its authoritative offset instead of guessing, and ``complete``
is only sent once every byte is there. A disk id comes back only after the
runtime has verified size, SHA-256 and the QCOW2 structure itself.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from pathlib import Path

from .connect import ConnectError, _authenticated_request
from .crypto import sign_request

CHUNK_BYTES = 4 * 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_transport(secret, host, cookie, scheme, timeout_s):
    def transport(route: str, body: bytes, content_type: str, extra_headers=None) -> dict:
        ts = int(time.time())
        nonce = secrets.token_urlsafe(12)
        headers = {
            "Content-Type": content_type,
            "X-TEN-Timestamp": str(ts),
            "X-TEN-Nonce": nonce,
            "X-TEN-Signature": sign_request(secret, ts, nonce, body),
        }
        if extra_headers:
            headers.update(extra_headers)
        # A callable mints a fresh cookie per request: multi-GB uploads can
        # outlast the 15-minute cookie just like long ISO downloads can.
        cookie_value = cookie() if callable(cookie) else cookie
        return _authenticated_request(
            secret, host, cookie_value, route,
            timeout_s=timeout_s, scheme=scheme, body=body, extra_headers=headers,
        )

    return transport


def _begin(transport, name: str, size: int, digest: str) -> dict:
    body = json.dumps({
        "action": "begin", "name": name, "size_bytes": size, "sha256": digest,
    }).encode()
    return transport("/tek/disk", body, "application/json")


def upload_disk(
    secret: bytes,
    host: str,
    cookie: str,
    path: str | Path,
    *,
    scheme: str = "https",
    chunk_bytes: int = CHUNK_BYTES,
    progress=None,
    timeout_s: float = 120,
    retries: int = 3,
    transport=None,
) -> str:
    """Upload ``path`` and return the runtime's disk id.

    ``transport(route, body, content_type, extra_headers) -> dict`` is
    injectable for tests; ``progress(offset, total)`` reports real bytes.
    """
    path = Path(path)
    size = path.stat().st_size
    digest = _sha256(path)
    if transport is None:
        transport = _default_transport(secret, host, cookie, scheme, timeout_s)

    begin = _begin(transport, path.name, size, digest)
    if begin.get("status") == "complete":
        return begin["disk_id"]
    upload_id = begin["upload_id"]
    offset = int(begin.get("offset", 0))
    failures = 0

    with path.open("rb") as handle:
        while offset < size:
            handle.seek(offset)
            data = handle.read(min(chunk_bytes, size - offset))
            try:
                result = transport(
                    "/tek/disk/chunk", data, "application/octet-stream",
                    {"X-TEN-Upload": upload_id, "X-TEN-Offset": str(offset)},
                )
                new_offset = int(result["offset"])
                if new_offset <= offset:
                    raise ConnectError(
                        "PROTOCOL", "The runtime did not advance the upload offset."
                    )
                offset = new_offset
                failures = 0
                if progress:
                    progress(offset, size)
            except ConnectError:
                failures += 1
                if failures > retries:
                    raise
                # Resume from the server's own offset, never from a local guess.
                begin = _begin(transport, path.name, size, digest)
                if begin.get("status") == "complete":
                    return begin["disk_id"]
                upload_id = begin["upload_id"]
                offset = int(begin.get("offset", 0))

    done = transport(
        "/tek/disk",
        json.dumps({"action": "complete", "upload_id": upload_id}).encode(),
        "application/json",
    )
    return done["disk_id"]
