"""The native guest viewer window ("Window VNC") on Windows, Linux and macOS.

Runs in its own process, started by :class:`tek_controller.viewer.ViewerLauncher`:

    python -m tek_controller.viewer_host        # kickoff URL arrives on stdin

The window is a real top-level native window (pywebview / WebView2, WebKitGTK,
or WKWebView, never a browser tab). It loads the runtime's single-use kickoff URL, which
sets the session cookie and redirects to the authenticated viewer page. The
page supplies the derived RFB password to noVNC itself, so there is no manual
VNC password prompt and the controller never handles that password.

Why WebView2 rather than a hand-written RFB client: the runtime's auth proxy
exposes the display only as a cookie- and Origin-gated WebSocket, and noVNC is
the proven RFB decoder / keyboard / mouse implementation for exactly that
transport. Hosting it in a dedicated window keeps the whole QEMU / websockify /
Cloudflare Tunnel security architecture intact instead of re-implementing RFB.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

WINDOW_TITLE = "TEN - Guest VM Display"
WINDOW_SIZE = (1280, 800)
WINDOW_MIN_SIZE = (640, 480)
BACKGROUND = "#0A0A0B"

# HTTPS everywhere; plain HTTP is accepted only for a loopback development runtime.
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def validate_viewer_url(url: str) -> str:
    """Allow HTTPS or exact-loopback HTTP, never credentials or lookalike hosts."""
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        if not hostname or parts.username or parts.password:
            raise ValueError("URL has no host or contains credentials")
        if parts.scheme == "https" or (parts.scheme == "http" and hostname in _LOOPBACK_HOSTS):
            return url
    except ValueError:
        pass
    raise ValueError("Refusing an insecure or credential-bearing viewer URL")


def _load_bridge() -> dict | None:
    """The Controller passes {'url','token'} in the environment, never argv."""
    raw = os.environ.get("TEN_EXPORT_BRIDGE", "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        url = str(data["url"])
        token = str(data["token"])
    except (ValueError, KeyError, TypeError):
        return None
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS:
        return None
    return {"url": url, "token": token}


class ExportApi:
    """The tiny API the page sees: start an export, read its progress."""

    def __init__(self, bridge: dict):
        self._url = bridge["url"]
        self._token = bridge["token"]

    def start_export(self) -> dict:
        return self._call("/export/start", "POST")

    def export_status(self) -> dict:
        return self._call("/export/status", "GET")

    def _call(self, path: str, method: str) -> dict:
        request = urllib.request.Request(
            self._url + path, method=method,
            headers={"X-TEN-Bridge": self._token},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                data = json.loads(response.read().decode())
                return data if isinstance(data, dict) else {"state": "error"}
        except urllib.error.HTTPError as exc:
            return {"state": "error", "message": f"The Controller refused the export ({exc.code})."}
        except Exception as exc:  # noqa: BLE001 - the page shows the reason
            return {"state": "error", "message": str(exc)}


def main() -> int:
    url = sys.stdin.readline().strip()
    if not url:
        print("No viewer URL supplied on stdin.", file=sys.stderr)
        return 2
    try:
        validate_viewer_url(url)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    from tek_core.platform import default_platform

    capabilities = default_platform().viewer_capabilities()
    if not capabilities["available"]:
        print(capabilities["reason"], file=sys.stderr)
        return 3
    try:
        import webview
    except Exception as exc:  # noqa: BLE001 - report any backend import failure
        print(
            f"The native viewer needs pywebview and {capabilities['dependency']} "
            f"(pip install pywebview): {exc}",
            file=sys.stderr,
        )
        return 3

    # The viewer must never hand a navigation off to the system browser.
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["ALLOW_DOWNLOADS"] = False

    try:
        bridge = _load_bridge()
        webview.create_window(
            WINDOW_TITLE,
            url,
            width=WINDOW_SIZE[0],
            height=WINDOW_SIZE[1],
            min_size=WINDOW_MIN_SIZE,
            background_color=BACKGROUND,
            text_select=False,
            js_api=ExportApi(bridge) if bridge else None,
        )
        # private_mode: cookies and storage die with the window.
        # debug=False: no devtools, no context menu, no browser accelerator keys.
        webview.start(gui=capabilities["backend"], private_mode=True, debug=False)
    except Exception as exc:  # noqa: BLE001 - surface a useful exit reason
        print(f"The native viewer window failed: {exc}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
