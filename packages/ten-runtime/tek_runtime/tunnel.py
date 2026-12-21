"""Cloudflare quick tunnel: start (idempotent), parse URL, stop.

Idempotent: if the tunnel is already running and its URL resolves publicly,
start() returns the existing URL. A URL copied from cloudflared logs is not
considered ready until its hostname resolves; this avoids printing a dead
trycloudflare.com address that the Controller cannot resolve.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from .secret_store import sanitized_child_env

_LOG = os.environ.get(
    "TEN_TUNNEL_LOG", str(Path(tempfile.gettempdir()) / "ten-cloudflared.log"),
)
_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
_DNS_READY_TIMEOUT_S = 20
_proc: subprocess.Popen | None = None


def _try_parse_log() -> str | None:
    try:
        txt = open(_LOG, errors="replace").read()
        m   = _URL_RE.search(txt)
        return m.group(0) if m else None
    except OSError:
        return None


def _dns_resolves(url: str) -> bool:
    """Check that the public tunnel hostname currently resolves to an IP."""
    hostname = urlsplit(url).hostname
    if not hostname:
        return False
    try:
        socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
        return True
    except (OSError, socket.gaierror):
        return False


def _wait_for_dns(url: str, timeout_s: float = _DNS_READY_TIMEOUT_S) -> bool:
    """Allow brief DNS propagation, but never return a known-unresolvable URL."""
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        if _dns_resolves(url):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def _wait_for_tunnel_url(timeout: float) -> str | None:
    """Wait for cloudflared URL and for the URL's hostname to resolve."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _proc is not None and _proc.poll() is not None:
            return None
        url = _try_parse_log()
        if url:
            dns_budget = min(_DNS_READY_TIMEOUT_S, max(0.0, deadline - time.monotonic()))
            return url if _wait_for_dns(url, dns_budget) else None
        time.sleep(1)
    return None


def _launch(extra_args: list[str] | None = None) -> None:
    global _proc
    if os.path.exists(_LOG):
        os.remove(_LOG)
    cmd = [
        "cloudflared", "tunnel",
        "--url", "http://127.0.0.1:6080",
        "--no-autoupdate",
        "--logfile", _LOG,
        *(extra_args or []),
    ]
    _proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=sanitized_child_env(),
    )


def start(timeout: int = 90) -> str:
    """Start the tunnel and return only a URL whose hostname resolves.

    If cloudflared prints a URL but its DNS remains unavailable, the tunnel is
    restarted once with explicit HTTP/2. A stale URL is never reported as ready.
    """
    global _proc

    # Reuse an existing tunnel only when its published name still resolves.
    if _proc is not None and _proc.poll() is None:
        url = _try_parse_log()
        if url and _wait_for_dns(url):
            print(f"  Tunnel already running: {url}")
            return url
        # The process may be alive while its public name has gone stale.
        stop()

    _launch()
    url = _wait_for_tunnel_url(timeout)
    if url:
        return url

    # Retry once with explicit http2 (also re-checks DNS before returning).
    stop()
    _launch(["--protocol", "http2"])
    url = _wait_for_tunnel_url(timeout)
    if url:
        return url

    stop()
    raise RuntimeError(
        "TUNNEL_FAILED: Cloudflare did not provide a DNS-resolvable tunnel URL "
        "after two attempts. The Controller cannot reach an unresolved host; "
        "check notebook-host DNS/egress and retry. This is not an API-key error."
    )


def stop() -> None:
    global _proc
    if _proc:
        _proc.terminate()
        try:
            _proc.wait(timeout=5)
        except Exception:
            _proc.kill()
            try:
                _proc.wait(timeout=2)   # reap: never leave a zombie
            except Exception:
                pass
        _proc = None
