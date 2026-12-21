"""Download an exported QCOW2 from the runtime into the local library.

``Export Disk`` leaves ``ten-export-<id>.qcow2`` on the runtime, which the user
otherwise has to fetch through the notebook provider. This client streams it in
bounded ranges over the same signed channel as uploads, resumes from the local
``.part`` file after a dropped connection, and only publishes a file that
matches the runtime's SHA-256 **and** parses as QCOW2. A partial download can
never appear in the library.

``transport(payload) -> dict | bytes`` is injectable for tests: it returns a
dict for ``list``/``delete`` and raw bytes for ``read``.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path

from .connect import ConnectError, _base_url, _make_ssl_context
from .crypto import sign_request
from .qcow2 import (
    Qcow2Error,
    Qcow2Info,
    available_path,
    inspect_file,
    register_import,
    safe_name,
    storage_dir,
)

CHUNK_BYTES = 4 * 1024**2


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_transport(secret, host, cookie, scheme, timeout_s):
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=_make_ssl_context())
    )
    url = f"{_base_url(host, scheme)}/tek/disk/export"

    def transport(payload: dict):
        body = json.dumps(payload).encode()
        ts = int(time.time())
        nonce = secrets.token_urlsafe(12)
        cookie_value = cookie() if callable(cookie) else cookie
        headers = {
            "Content-Type": "application/json",
            "X-TEN-Timestamp": str(ts),
            "X-TEN-Nonce": nonce,
            "X-TEN-Signature": sign_request(secret, ts, nonce, body),
            "Cookie": f"tek_session={cookie_value}",
            "Origin": f"{scheme}://{host}",
            "Connection": "close",
        }
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with opener.open(request, timeout=timeout_s) as response:
                raw = response.read()
                if response.headers.get_content_type() == "application/octet-stream":
                    return raw
                return json.loads(raw.decode())
        except urllib.error.HTTPError as exc:
            try:
                failure = json.loads(exc.read().decode())
                code = failure.get("code", "HTTP_ERROR")
                message = failure.get("message", f"HTTP {exc.code}")
            except Exception:
                code, message = "HTTP_ERROR", f"HTTP {exc.code}"
            if exc.code == 401:
                code = "AUTH_FAILED"
                message = "The session cookie was rejected. Reconnect to mint a fresh one."
            elif exc.code == 403:
                code = "ORIGIN_FAILED"
            elif exc.code == 410:
                code = "SESSION_ENDED"
            raise ConnectError(code, message) from exc
        except (TimeoutError, OSError) as exc:
            raise ConnectError("TUNNEL_FAILED", str(exc)) from exc

    return transport


def list_exports(transport) -> list[dict]:
    """Exports the runtime can serve, with size and SHA-256."""
    payload = transport({"action": "list"})
    exports = payload.get("exports", []) if isinstance(payload, dict) else []
    return [item for item in exports if isinstance(item, dict) and item.get("export_id")]


def download_export(
    transport,
    export_id: str,
    *,
    library: str | Path | None = None,
    chunk_bytes: int = CHUNK_BYTES,
    progress=None,
    retries: int = 3,
) -> Qcow2Info:
    """Download ``export_id`` and return the published library entry."""
    library = Path(library) if library else storage_dir()
    library.mkdir(parents=True, exist_ok=True)
    available = {item["export_id"]: item for item in list_exports(transport)}
    meta = available.get(export_id)
    if meta is None:
        raise ConnectError(
            "EXPORT_NOT_FOUND", "That export is not available on the runtime.",
        )
    size = int(meta["size_bytes"])
    expected = str(meta["sha256"])

    name = safe_name(export_id)
    destination = library / name
    if destination.exists():
        destination = available_path(library, name)
    part = library / f".download-{export_id}.part"
    if part.exists() and part.stat().st_size > size:
        part.unlink()
    offset = part.stat().st_size if part.exists() else 0
    failures = 0

    with part.open("ab") as handle:
        while offset < size:
            try:
                data = transport({
                    "action": "read", "export_id": export_id,
                    "offset": offset, "length": chunk_bytes,
                })
            except ConnectError:
                failures += 1
                if failures > retries:
                    raise
                continue
            if not isinstance(data, bytes) or not data:
                raise ConnectError(
                    "PROTOCOL", "The runtime did not return disk data.",
                )
            if len(data) > chunk_bytes or offset + len(data) > size:
                raise ConnectError(
                    "PROTOCOL", "The runtime returned more bytes than requested.",
                )
            handle.write(data)
            offset += len(data)
            failures = 0
            if progress:
                progress(offset, size)

    digest = _sha256(part)
    if digest != expected:
        part.unlink(missing_ok=True)
        raise ConnectError(
            "EXPORT_HASH_MISMATCH",
            "The downloaded disk does not match the runtime's SHA-256; nothing was saved.",
        )
    try:
        inspect_file(part, use_qemu_img=False)
    except Qcow2Error:
        part.unlink(missing_ok=True)
        raise
    part.replace(destination)
    info = inspect_file(destination, use_qemu_img=False)
    register_import(info, digest, export_id)
    return info


def download_from_runtime(
    secret: bytes,
    host: str,
    cookie,
    export_id: str,
    **kwargs,
) -> Qcow2Info:
    """Convenience wrapper that builds the signed HTTP transport."""
    scheme = kwargs.pop("scheme", "https")
    timeout_s = kwargs.pop("timeout_s", 120)
    transport = _default_transport(secret, host, cookie, scheme, timeout_s)
    return download_export(transport, export_id, **kwargs)
