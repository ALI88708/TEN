"""Loopback bridge between the guest display window and the Controller.

The display window is a WebView2 page served by the runtime; it holds the
session cookie but never the signing secret. It cannot perform a signed export.
Instead its tiny pywebview host exposes ``start_export`` / ``export_status``,
which forward to this token-guarded ``127.0.0.1`` server. All signed work stays
inside the Controller process.

Security:

* the listener binds loopback only, on an ephemeral port;
* every request must carry the per-launch ``X-TEN-Bridge`` token, compared in
  constant time;
* a request without the token, or with the wrong one, is a plain 403.
"""
from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_IDLE = "idle"
_RUNNING = "running"
_DONE = "done"
_ERROR = "error"


class ExportBridge:
    """Run ``runner(progress) -> Path`` once, on request, and report its state."""

    def __init__(self, runner, *, host: str = "127.0.0.1"):
        self._runner = runner
        self._host = host
        self._state = _IDLE
        self._message = ""
        self._percent: float | None = None
        self._folder: str | None = None
        self._lock = threading.RLock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._token = secrets.token_urlsafe(24)
        self._info: dict | None = None

    # -- lifecycle --------------------------------------------------------

    def start(self) -> dict:
        """Bind the loopback server (idempotent) and return url + token."""
        if self._info is not None:
            return self._info
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):  # noqa: D401 - silence access logs
                return

            def _authorised(self) -> bool:
                supplied = self.headers.get("X-TEN-Bridge", "")
                return hmac.compare_digest(supplied, bridge._token)

            def _send(self, code: int, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler contract
                if not self._authorised():
                    self._send(403, {"code": "FORBIDDEN"})
                    return
                if self.path.split("?")[0] == "/export/status":
                    self._send(200, bridge.status())
                    return
                self._send(404, {"code": "NOT_FOUND"})

            def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler contract
                if not self._authorised():
                    self._send(403, {"code": "FORBIDDEN"})
                    return
                if self.path.split("?")[0] == "/export/start":
                    self._send(*bridge.request_start())
                    return
                self._send(404, {"code": "NOT_FOUND"})

        self._server = ThreadingHTTPServer((self._host, 0), Handler)
        self._server.daemon_threads = True
        port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self._info = {"url": f"http://{self._host}:{port}", "token": self._token}
        return self._info

    def stop(self) -> None:
        server, self._server = self._server, None
        self._info = None
        if server is not None:
            server.shutdown()
            server.server_close()
        self._thread = None

    # -- state ------------------------------------------------------------

    def status(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "message": self._message,
                "percent": self._percent,
                "folder": self._folder,
            }

    def request_start(self) -> tuple[int, dict]:
        """202 for a new run, 200 when a finished result is reused."""
        with self._lock:
            if self._state == _RUNNING:
                return 202, self.status()
            if self._state == _DONE:
                return 200, self.status()
            self._state = _RUNNING
            self._message = "Exporting the disk on the runtime…"
            self._percent = None
            self._folder = None
        threading.Thread(target=self._work, daemon=True).start()
        return 202, self.status()

    def _progress(self, message: str, percent) -> None:
        with self._lock:
            self._message = str(message)
            self._percent = None if percent is None else float(percent)

    def _work(self) -> None:
        try:
            folder = self._runner(self._progress)
        except Exception as exc:  # noqa: BLE001 - the window shows the reason
            with self._lock:
                self._state = _ERROR
                self._message = str(exc) or type(exc).__name__
                self._percent = None
            return
        with self._lock:
            self._state = _DONE
            self._message = self._message or "Export complete."
            self._percent = 100.0
            self._folder = str(Path(folder))


def open_folder(path) -> None:
    """Reveal a folder in the user's file manager; never raise."""
    from tek_core.platform import default_platform

    try:
        default_platform().open_folder(Path(path))
    except Exception:  # noqa: BLE001 - opening a file manager is a convenience only
        return
