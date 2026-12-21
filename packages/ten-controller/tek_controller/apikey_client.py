"""Signed client for the runtime's ``/tek/apikey`` route.

Uses exactly the same cookie + Origin + HMAC(timestamp + single-use nonce +
body) scheme as every other signed route; there is no second credential. The
key material travels only inside this authenticated HTTPS channel and is never
written to a log, a URL, or an exception message.
"""
from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.request

from .connect import ConnectError, _base_url, _make_ssl_context
from .crypto import sign_request

REDACTED = "<api-key>"


def _transport(secret: bytes, host: str, cookie, scheme: str, timeout_s: float):
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=_make_ssl_context())
    )
    url = f"{_base_url(host, scheme)}/tek/apikey"

    def call(payload: dict) -> dict:
        body = json.dumps(payload).encode()
        ts = int(time.time())
        nonce = secrets.token_urlsafe(12)
        cookie_value = cookie() if callable(cookie) else cookie
        request = urllib.request.Request(
            url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "X-TEN-Timestamp": str(ts),
                "X-TEN-Nonce": nonce,
                "X-TEN-Signature": sign_request(secret, ts, nonce, body),
                "Cookie": f"tek_session={cookie_value}",
                "Origin": f"{scheme}://{host}",
                "Connection": "close",
            },
        )
        try:
            with opener.open(request, timeout=timeout_s) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                failure = json.loads(exc.read().decode())
                code = failure.get("code", "HTTP_ERROR")
                message = failure.get("message", f"HTTP {exc.code}")
            except Exception:
                code, message = "HTTP_ERROR", f"HTTP {exc.code}"
            if exc.code == 401:
                code = "AUTH_FAILED"
                message = (
                    "The runtime rejected this API key. If the key was rotated on "
                    "another Controller, paste the current key again."
                )
            raise ConnectError(code, message) from exc
        except (TimeoutError, OSError) as exc:
            raise ConnectError("TUNNEL_FAILED", str(exc)) from exc

    return call


def apikey_status(secret, host, cookie, *, scheme="https", timeout_s=15, transport=None):
    call = transport or _transport(secret, host, cookie, scheme, timeout_s)
    return call({"action": "status"})


def apikey_sync(secret, host, cookie, *, scheme="https", timeout_s=15, transport=None):
    """Recover the current key after a dropped rotation (grace-bounded)."""
    call = transport or _transport(secret, host, cookie, scheme, timeout_s)
    return call({"action": "sync"})


def rotate_api_key(secret, host, cookie, *, scheme="https", timeout_s=30, transport=None):
    """Rotate the runtime's key. Returns metadata + the new secret, once."""
    call = transport or _transport(secret, host, cookie, scheme, timeout_s)
    result = call({"action": "rotate"})
    if not result.get("secret"):
        raise ConnectError("ROTATE_FAILED", "The runtime did not return a new API key.")
    return result


def rotate_if_due(
    secret, host, cookie, metadata: dict, *,
    now: float | None = None, margin_s: float = 48 * 3600, **kwargs,
) -> dict | None:
    """Renew automatically before the 7-day expiry; never on a mere restart."""
    if not metadata:
        return None
    now = time.time() if now is None else now
    expires = float(metadata.get("expires_at", 0))
    if not expires or now < expires - margin_s:
        return None
    return rotate_api_key(secret, host, cookie, **kwargs)
