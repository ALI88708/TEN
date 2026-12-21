"""Fetch and validate the session descriptor from the live runtime.

Root causes of the original "Fetch & Connect hangs forever" bug:

BUG A — Lambda closure (Python 3 exception scoping):
  In Python 3, the exception variable `exc` in an `except` clause is deleted
  when the clause exits.  The deferred lambda `lambda: self._on_fetch_error(exc)`
  captures `exc` by name, but `exc` is gone by the time `root.after()` runs it,
  causing a silent `NameError`.  Error callbacks never fire; the UI stays on
  "Fetching…" indefinitely.
  FIX: capture the exception before the except block exits:
    `except ConnectError as exc: _e=exc; self.root.after(0, lambda e=_e: cb(e))`
  (This fix lives in app.py where the lambda is built; connect.py documents it here.)

BUG B — SSL ALPN / HTTP-version mismatch with Cloudflare:
  Cloudflare Quick Tunnel (trycloudflare.com) advertises h2 (HTTP/2) during the
  TLS ALPN handshake.  Python's `http.client` / `urllib.request` negotiates h2
  but then sends an HTTP/1.1 request on the same socket.  Cloudflare waits ~2
  minutes for the HTTP/2 connection preface before closing the connection.
  FIX: build a custom ssl.SSLContext that restricts ALPN to ["http/1.1"] so
  Cloudflare serves HTTP/1.1 on this connection.

Connection phases (returned as ConnectError.code):
  TIMEOUT          — socket-level timeout, no data received
  TUNNEL_FAILED    — TCP/DNS failure, tunnel not reachable
  NOT_READY        — 503, runtime still initialising
  AUTH_FAILED      — 401 or fingerprint mismatch
  DESCRIPTOR_ERROR — descriptor JSON invalid or expired
  HTTP_ERROR       — other unexpected HTTP status
"""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request

from .crypto import descriptor_token, fingerprint
from .descriptor import DescriptorError, parse_descriptor

_DEFAULT_TIMEOUT_S = 30


class ConnectError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code    = code
        self.message = message


def _make_ssl_context() -> ssl.SSLContext:
    """Return an SSLContext that forces HTTP/1.1 ALPN.

    Without this, Cloudflare Quick Tunnel negotiates h2 during TLS, but
    Python's http.client speaks only HTTP/1.1 on the wire.  Cloudflare then
    waits ~2 min for the HTTP/2 preface before timing out.
    """
    ctx = ssl.create_default_context()
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


def _base_url(host: str, scheme: str) -> str:
    if scheme == "https":
        return f"https://{host}"
    if scheme == "http" and host.split(":")[0] in ("127.0.0.1", "localhost"):
        return f"http://{host}"          # plaintext is allowed ONLY for loopback (tests)
    raise ValueError("plain http is only allowed for 127.0.0.1/localhost")


def fetch_descriptor(
    secret: bytes,
    host: str,
    *,
    verify_expiry: bool = True,
    timeout_s: int = _DEFAULT_TIMEOUT_S,
    scheme: str = "https",
) -> dict:
    """Fetch the session descriptor from the runtime and validate it.

    Phases and their ConnectError codes:
      1. DNS + TCP connect         → TUNNEL_FAILED
      2. TLS handshake             → TUNNEL_FAILED (SSL error)
      3. HTTP GET /tek/descriptor  → TIMEOUT / AUTH_FAILED / NOT_READY / HTTP_ERROR
      4. Parse + validate          → DESCRIPTOR_ERROR / AUTH_FAILED
    """
    token = descriptor_token(secret)
    url   = f"{_base_url(host, scheme)}/tek/descriptor"

    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            # Explicitly request HTTP/1.1 keep-alive semantics.
            # Cloudflare respects Connection: close and won't reuse the socket.
            "Connection":    "close",
        },
    )

    # Custom opener forces HTTP/1.1 ALPN — fixes BUG B.
    ssl_ctx = _make_ssl_context()
    opener  = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_ctx)
    )

    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode()

    except socket.timeout:
        raise ConnectError(
            "TIMEOUT",
            f"The runtime did not respond within {timeout_s} s. "
            "The tunnel may still be starting — wait 10 seconds and retry.",
        )
    except TimeoutError:
        # On Python 3.11+, socket.timeout is an alias for TimeoutError
        raise ConnectError(
            "TIMEOUT",
            f"Connection timed out after {timeout_s} s. Try again in a moment.",
        )
    except ssl.SSLError as exc:
        raise ConnectError(
            "TUNNEL_FAILED",
            f"TLS error connecting to {host}: {exc.reason}. "
            "Check that the tunnel hostname is correct.",
        )
    except urllib.error.HTTPError as exc:
        body, code = "", "HTTP_ERROR"
        try:
            body = exc.read().decode()
            code = json.loads(body).get("code", "HTTP_ERROR")
        except Exception:
            pass
        if exc.code == 503:
            raise ConnectError(
                "NOT_READY",
                "Runtime is still initializing (503). "
                "Wait a few seconds and retry.",
            )
        if exc.code == 401:
            raise ConnectError(
                "AUTH_FAILED",
                "Authentication failed (401). Paste the API key printed by "
                "the notebook (Connection → Paste Key), or make sure the "
                "controller secret matches TEN_SESSION_SECRET set in the "
                "runtime environment.",
            )
        raise ConnectError(code, f"HTTP {exc.code}: {body[:300]}") from exc

    except urllib.error.URLError as exc:
        reason = str(exc.reason)
        raise ConnectError(
            "TUNNEL_FAILED",
            f"Could not reach {host}: {reason}. "
            "Verify the tunnel hostname and that the remote runtime is running.",
        ) from exc

    except OSError as exc:
        raise ConnectError(
            "TUNNEL_FAILED",
            f"Network error: {exc}.",
        ) from exc

    # Parse and validate the descriptor
    try:
        desc = parse_descriptor(raw, check_expiry=verify_expiry)
    except DescriptorError as exc:
        raise ConnectError("DESCRIPTOR_ERROR", str(exc)) from exc

    # Verify that the runtime is using the same secret
    expected_fp = fingerprint(secret)
    actual_fp   = desc.secret_fingerprint          # parse_descriptor returns a SessionDescriptor
    if actual_fp != expected_fp:
        raise ConnectError(
            "AUTH_FAILED",
            "Secret fingerprint mismatch. "
            "The runtime is not using the same TEN_SESSION_SECRET. "
            f"Expected {expected_fp}, got {actual_fp}.",
        )

    return json.loads(raw)      # the validated descriptor as a dict (what the UI layer consumes)


def build_kickoff_url(secret: bytes, host: str, *, scheme: str = "https") -> str:
    """A FRESH single-use URL that authenticates the native viewer window.

    The window loads this URL; the runtime sets the session cookie and redirects
    to ``/tek/viewer``, whose page supplies the RFB password itself. Every call
    mints a new (timestamp, nonce, token), so a closed window can be reopened.
    The token is valid for ~5 minutes and works once. Never log it.
    """
    import secrets as _s
    import time as _t
    from .crypto import kickoff_token_v2 as _k2
    ts, nonce = int(_t.time()), _s.token_urlsafe(12)
    return f"{_base_url(host, scheme)}/tek/kickoff?ts={ts}&n={nonce}&k={_k2(secret, ts, nonce)}"


def fetch_with_retry(
    secret: bytes,
    host: str,
    *,
    verify_expiry: bool = True,
    timeout_s: int = _DEFAULT_TIMEOUT_S,
    max_attempts: int = 5,
    base_backoff_s: float = 3.0,
    on_attempt: "Callable[[int, str], None] | None" = None,
) -> dict:
    """Retry fetch_descriptor with exponential backoff.

    Retries on TIMEOUT and NOT_READY (retryable errors).
    Raises immediately on AUTH_FAILED or DESCRIPTOR_ERROR (permanent errors).

    Parameters
    ----------
    on_attempt   Called with (attempt_number, status_message) before each retry.
    """
    from typing import Callable
    _RETRYABLE = {"TIMEOUT", "NOT_READY", "TUNNEL_FAILED"}
    last_exc: ConnectError | None = None

    for attempt in range(1, max_attempts + 1):
        if on_attempt:
            on_attempt(attempt, f"Attempt {attempt}/{max_attempts}…")
        try:
            return fetch_descriptor(secret, host,
                                    verify_expiry=verify_expiry,
                                    timeout_s=timeout_s)
        except ConnectError as exc:
            last_exc = exc
            if exc.code not in _RETRYABLE:
                raise  # permanent failure — do not retry
            if attempt < max_attempts:
                wait = min(base_backoff_s * (2 ** (attempt - 1)), 30.0)
                if on_attempt:
                    on_attempt(attempt, f"{exc.code}: {exc.message[:60]}… retrying in {wait:.0f}s")
                import time as _t
                _t.sleep(wait)

    raise last_exc  # type: ignore[misc]


def fetch_metrics(secret: bytes, host: str, session_cookie: str, *, timeout_s: int = 8,
                  scheme: str = "https") -> dict:
    """Fetch live host metrics from /tek/metrics."""
    ssl_ctx = _make_ssl_context()
    opener  = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_ctx))
    req = urllib.request.Request(
        f"{_base_url(host, scheme)}/tek/metrics",
        headers={"Cookie": f"tek_session={session_cookie}", "Connection": "close"},
    )
    try:
        import json as _j
        with opener.open(req, timeout=timeout_s) as r:
            return _j.loads(r.read().decode())
    except socket.timeout:
        raise ConnectError("TIMEOUT","Metrics request timed out.")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ConnectError("AUTH_FAILED", "Session cookie rejected (expired or wrong session).")
        raise ConnectError("HTTP_ERROR", f"HTTP {exc.code}")
    except urllib.error.URLError as exc:
        raise ConnectError("TUNNEL_FAILED", str(exc.reason))


def _authenticated_request(
    secret: bytes,
    host: str,
    session_cookie: str,
    path: str,
    *,
    timeout_s: float,
    scheme: str,
    action: str | None = None,
    body: bytes | None = None,
    extra_headers: dict | None = None,
) -> dict:
    """Send one cookie-authorized runtime request and return its JSON object."""
    url = f"{_base_url(host, scheme)}{path}"
    headers = {
        "Cookie": f"tek_session={session_cookie}",
        "Origin": f"{scheme}://{host}",
        "Connection": "close",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = body
    if action is not None:
        data = json.dumps({"action": action}).encode()
    if data is not None:
        # Raw disk chunks use application/octet-stream; JSON stays the default.
        headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data is not None else "GET",
    )
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=_make_ssl_context())
    )
    try:
        with opener.open(request, timeout=timeout_s) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode())
            code = payload.get("code", "HTTP_ERROR")
            message = payload.get("message", f"HTTP {exc.code}")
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
    except (socket.timeout, TimeoutError):
        raise ConnectError("TIMEOUT", f"Runtime request timed out after {timeout_s:g} s.")
    except urllib.error.URLError as exc:
        raise ConnectError("TUNNEL_FAILED", str(exc.reason))
    except json.JSONDecodeError:
        raise ConnectError("HTTP_ERROR", "The runtime returned invalid JSON.")


def provision_guest(
    secret: bytes,
    host: str,
    session_cookie: str,
    payload: dict,
    *,
    timeout_s: float = 30,
    scheme: str = "https",
) -> dict:
    """Send the single signed guest-configuration request to /tek/provision.

    The body is canonical JSON so the HMAC covers exactly the bytes sent.
    A 202 means the runtime accepted the configuration and is now booting;
    it never means the guest OS is ready.
    """
    import secrets as _secrets
    import time as _time

    from .crypto import sign_request

    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    ts = int(_time.time())
    nonce = _secrets.token_urlsafe(12)
    headers = {
        "X-TEN-Timestamp": str(ts),
        "X-TEN-Nonce": nonce,
        "X-TEN-Signature": sign_request(secret, ts, nonce, body),
    }
    return _authenticated_request(
        secret, host, session_cookie, "/tek/provision",
        timeout_s=timeout_s, scheme=scheme, body=body, extra_headers=headers,
    )


def fetch_status(
    secret: bytes, host: str, session_cookie: str, *,
    timeout_s: float = 8, scheme: str = "https",
) -> dict:
    return _authenticated_request(
        secret, host, session_cookie, "/tek/status",
        timeout_s=timeout_s, scheme=scheme,
    )


def fetch_control(
    secret: bytes, host: str, session_cookie: str, *,
    timeout_s: float = 8, scheme: str = "https",
) -> dict:
    return _authenticated_request(
        secret, host, session_cookie, "/tek/control",
        timeout_s=timeout_s, scheme=scheme,
    )


def control_vm(
    secret: bytes, host: str, session_cookie: str, action: str, *,
    timeout_s: float = 15, scheme: str = "https",
) -> dict:
    """Request a VM operation. A 202 response is accepted, never 'completed'."""
    if action not in ("reset", "shutdown", "export"):
        raise ValueError("action must be reset, shutdown, or export")
    return _authenticated_request(
        secret, host, session_cookie, "/tek/control",
        timeout_s=timeout_s, scheme=scheme, action=action,
    )
