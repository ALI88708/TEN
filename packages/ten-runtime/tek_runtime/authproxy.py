"""Auth proxy — the only listener exposed through the Cloudflare tunnel.

Port 6080 (tunneled).

Session readiness:
  AuthProxy starts with _ready=False. No auth endpoint responds until
  mark_ready(session_id, descriptor_json, tunnel_host) is called, which
  sets all three fields under a lock and then atomically flips _ready.
  This eliminates the race where session_id is non-"pending" but
  descriptor_json is still "{}".

WebSocket lifecycle:
  Every active WebSocket pipe is tracked in _active_pipes (guarded by
  _pipes_lock). stop() closes all tracked sockets before shutting down
  the HTTP server, then waits briefly for pipe threads to notice and exit.

Rate limiting:
  /tek/auth and /tek/kickoff: max 10 attempts per IP per 5 minutes.

Security properties:
  - No secret, token, password, or cookie value appears in logs.
  - Origin/Sec-Fetch-Site checked on POST /tek/auth and WS upgrade.
  - WebSocket auth validated BEFORE the 101 response is sent.
  - Cookie: HttpOnly, Secure, SameSite=Strict, HMAC-signed, with expiry.
  - Kickoff token: single-use (boolean flag).
  - 503 returned on any auth request before mark_ready() is called.
"""
from __future__ import annotations

import http.server
import json
import mimetypes
import os
import select
import socket
import socketserver
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import subprocess as _subproc
import time as _time
import threading as _threading
from .crypto import (
    make_cookie_value,
    verify_auth_token,
    verify_cookie_value,
    verify_descriptor_token,
    verify_kickoff_token,
    verify_kickoff_v2,
)
from .apikey import encode_key as encode_api_key
from .operations import OperationError
from .provision import MAX_BODY_BYTES, ProvisionError, verify_request
from .disk_upload import DiskError
from .snapshots import SnapshotError

# Raw upload chunks are bigger than control JSON but still bounded per request.
MAX_CHUNK_BYTES = 8 * 1024 * 1024
from .viewer import VIEWER_PATH, render_viewer_page

_NOVNC_ROOT   = Path("/usr/share/novnc")
_PROXY_PORT   = 6080
_BACKEND_HOST = "127.0.0.1"
_BACKEND_PORT = 6081
_COOKIE_NAME  = "tek_session"
_COOKIE_TTL   = 900   # 15 min


# ======================================================================
# Rate limiter
# ======================================================================

class _RateLimiter:
    """Per-key sliding-window counter. Thread-safe."""

    def __init__(self, max_attempts: int = 10, window_s: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_s     = window_s
        self._counts: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def is_allowed(self, key: str) -> bool:
        """Return True and increment. Return False if limit exceeded."""
        now = time.time()
        with self._lock:
            # Expired client entries must not accumulate for the full runtime
            # session when many edge IPs are seen over time.
            for old_key, (_, win_start) in list(self._counts.items()):
                if now - win_start > self.window_s:
                    del self._counts[old_key]
            count, win_start = self._counts.get(key, (0, now))
            if now - win_start > self.window_s:
                count, win_start = 0, now
            if count >= self.max_attempts:
                return False
            self._counts[key] = (count + 1, win_start)
            return True

    def reset(self, key: str) -> None:
        with self._lock:
            self._counts.pop(key, None)


# ======================================================================
# Session state bundle — set atomically by mark_ready()
# ======================================================================

class _SessionState:
    """Holds the three fields that must be consistent when _ready is True."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready          = False
        self._session_id     = "pending"
        self._descriptor_json = "{}"
        self._tunnel_host    = ""

    def mark_ready(
        self, session_id: str, descriptor_json: str, tunnel_host: str
    ) -> None:
        """Set all fields and flip _ready atomically under a lock."""
        with self._lock:
            self._session_id      = session_id
            self._descriptor_json = descriptor_json
            self._tunnel_host     = tunnel_host
            self._ready           = True   # written last

    def snapshot(self) -> tuple[bool, str, str, str]:
        """Return (ready, session_id, descriptor_json, tunnel_host) consistently."""
        with self._lock:
            return (
                self._ready,
                self._session_id,
                self._descriptor_json,
                self._tunnel_host,
            )

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._ready

    # Convenience setters kept for tests / proxy internal use
    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    @property
    def descriptor_json(self) -> str:
        with self._lock:
            return self._descriptor_json

    @property
    def tunnel_host(self) -> str:
        with self._lock:
            return self._tunnel_host


# ======================================================================
# Request handler
# ======================================================================

_WS_MAX_PAYLOAD = 1 << 20   # 1 MiB — terminal input frames are tiny; larger = hostile/buggy
_TERM_RESIZE_PREFIX = b"\x00TEN/1/RESIZE:"


def _parse_terminal_resize(payload: bytes) -> tuple[int, int] | None:
    """Parse the private, bounded PTY resize control message."""
    if not payload.startswith(_TERM_RESIZE_PREFIX):
        return None
    try:
        rows_raw, cols_raw = payload[len(_TERM_RESIZE_PREFIX):].split(b":", 1)
        rows, cols = int(rows_raw), int(cols_raw)
    except (ValueError, TypeError):
        return None
    if not (5 <= rows <= 300 and 20 <= cols <= 500):
        return None
    return rows, cols


def _set_terminal_size(master_fd: int, rows: int, cols: int, pid: int | None = None) -> None:
    """Resize a PTY safely and notify its foreground process group."""
    import fcntl
    import signal
    import struct
    import termios

    rows = min(300, max(5, int(rows)))
    cols = min(500, max(20, int(cols)))
    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    if pid and os.name == "posix":
        try:
            os.killpg(pid, signal.SIGWINCH)
        except OSError:
            pass


def _ws_text_frame(payload: bytes) -> bytes:
    """Build one unmasked server text frame (RFC 6455).

    The old inline encoder used ``n.to_bytes(2, 'big')`` unconditionally,
    which raised OverflowError for any output line >= 64 KiB and killed
    the terminal stream.
    """
    n = len(payload)
    if n < 126:
        header = bytes([0x81, n])
    elif n < 65536:
        header = bytes([0x81, 126]) + n.to_bytes(2, "big")
    else:
        header = bytes([0x81, 127]) + n.to_bytes(8, "big")
    return header + payload


def _recv_exact(sock, n: int) -> bytes | None:
    """Read exactly ``n`` bytes from ``sock``; None if the peer closes early.

    A single ``sock.recv(n)`` may return fewer bytes than asked — the old
    terminal loop wrote such partial reads straight to bash (truncated
    pasted input) and mis-parsed split frame headers.
    """
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _parse_content_length(raw: str | None) -> int | None:
    """Parse Content-Length defensively.

    Returns None for non-integer or negative values: int() raised an
    unhandled ValueError on garbage headers, and a negative value made
    ``rfile.read(n)`` block until the client closed (thread exhaustion).
    """
    try:
        value = int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _is_websocket_upgrade_response(response: bytes) -> bool:
    """Only a real HTTP 101 response may become a bidirectional WebSocket pipe."""
    status_line = response.split(b"\r\n", 1)[0]
    parts = status_line.split(b" ", 2)
    return len(parts) >= 2 and parts[0].startswith(b"HTTP/") and parts[1] == b"101"


def _terminate_process(proc) -> None:
    """Terminate a terminal child and always reap it, escalating if needed.

    ``proc`` may be any Popen-like object; ``pid`` is read defensively so a
    pid-less test double never crashes the cleanup path (a real
    ``subprocess.Popen`` always has one, so production behavior is unchanged).
    """
    if proc.poll() is not None:
        return
    pid = getattr(proc, "pid", None)
    try:
        if os.name == "posix" and pid is not None:
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, 15)
                else:
                    proc.terminate()
            except OSError:
                proc.terminate()
        else:
            proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=2)
        return
    except (_subproc.TimeoutExpired, OSError):
        pass
    try:
        if os.name == "posix" and pid is not None:
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, 9)
                else:
                    proc.kill()
            except OSError:
                proc.kill()
        else:
            proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2)
    except (_subproc.TimeoutExpired, OSError):
        pass


class _Handler(http.server.BaseHTTPRequestHandler):
    @property
    def proxy(self) -> "AuthProxy":
        """Access the AuthProxy via the server object.
        self.server is set by BaseRequestHandler.__init__ BEFORE handle()
        is called, so this property is always safe to use inside do_GET/do_POST.
        """
        return self.server._proxy  # type: ignore[attr-defined]


    def log_message(self, fmt: str, *args: object) -> None:
        pass   # never log — avoids accidental credential exposure

    # ------------------------------------------------------------------ #
    # Routing                                                              #
    # ------------------------------------------------------------------ #

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path   = parsed.path

        if path == "/tek/descriptor":
            self._handle_descriptor()
        elif path == "/tek/health":
            self._handle_health()
        elif path == "/tek/metrics":
            self._handle_metrics()
        elif path == "/tek/status":
            self._handle_status()
        elif path == "/tek/control":
            self._handle_control_get()
        elif path == "/tek/terminal":
            if self.headers.get("Upgrade","").lower()=="websocket":
                self._handle_terminal_upgrade()
            else:
                self._json(400,"BAD_REQUEST","WebSocket upgrade required.")
        elif path == VIEWER_PATH:
            self._handle_viewer()
        elif path == "/tek/kickoff":
            qs = parse_qs(parsed.query)
            self._handle_kickoff(qs.get("t", [""])[0], qs)
        elif path in ("/websockify", "/websockify/"):
            if self.headers.get("Upgrade", "").lower() == "websocket":
                self._handle_ws_upgrade()
            else:
                self._json(400, "BAD_REQUEST", "WebSocket upgrade required.")
        else:
            self._serve_static(path)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/tek/auth":
            self._handle_auth()
        elif path == "/tek/control":
            self._handle_control()
        elif path == "/tek/provision":
            self._handle_provision()
        elif path == "/tek/disk":
            self._handle_disk()
        elif path == "/tek/disk/chunk":
            self._handle_disk_chunk()
        elif path == "/tek/disk/export":
            self._handle_disk_export()
        elif path == "/tek/snapshots":
            self._handle_snapshots()
        elif path == "/tek/apikey":
            self._handle_apikey()
        else:
            self._json(404, "NOT_FOUND", "Not found.")

    # ------------------------------------------------------------------ #
    # Guards                                                               #
    # ------------------------------------------------------------------ #

    def _session_ready(self) -> bool:
        """Return False (and send an error) unless the session is live."""
        if self.proxy.expire_if_needed():
            self._json(410, "SESSION_ENDED", "The session has expired.")
            return False
        if not self.proxy.state.ready:
            self._json(503, "NOT_READY",
                       "Session is initializing. Try again in a few seconds.")
            return False
        return True

    def _rate_check(self, key: str) -> bool:
        if not self.proxy.rate_limiter.is_allowed(key):
            self._json(429, "RATE_LIMITED",
                       "Too many attempts. Try again later.")
            return False
        return True

    def _client_ip(self) -> str:
        """Best-effort client IP for rate-limit keying.

        Behind a tunnel every TCP connection arrives from cloudflared on
        loopback, so client_address would rate-limit ALL clients as one
        key (letting any remote client exhaust everyone's budget).  The
        Cloudflare edge overwrites Cf-Connecting-Ip per real client; a
        direct loopback caller can only spoof it locally (already inside
        the trust boundary), and the value is length-capped so the
        limiter dict cannot be grown with arbitrary strings.
        """
        forwarded = (self.headers.get("Cf-Connecting-Ip") or "").strip()[:64]
        server = getattr(self, "server", None)
        proxy = getattr(server, "_proxy", None)
        trust_forwarded = getattr(proxy, "trust_forwarded_ip", True)
        if forwarded and trust_forwarded:
            return forwarded
        return self.client_address[0] if self.client_address else "unknown"

    # ------------------------------------------------------------------ #
    # Endpoints                                                            #
    # ------------------------------------------------------------------ #

    def _handle_health(self) -> None:
        """Public health check — no authentication required.
        Returns 200 if the proxy is running (session may still be initializing).
        Returns 503 if the proxy is not yet ready to serve authenticated requests.
        """
        ready, sid, _, _ = self.proxy.state.snapshot()
        body = json.dumps({
            "status": "ready" if ready else "initializing",
            "session_ready": ready,
            "time": _time.time(),
        }).encode()
        code = 200 if ready else 503
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle_status(self) -> None:
        """Runtime/session state — requires the same cookie as other telemetry."""
        if not self._session_ready():
            return
        if not self._check_origin():
            self._json(403, "FORBIDDEN_ORIGIN", "Origin check failed.")
            return
        _, sid, _, _ = self.proxy.state.snapshot()
        cookie = self._get_cookie(_COOKIE_NAME)
        if not cookie or not self.proxy.verify_cookie(sid, cookie):
            self._json(401, "AUTH_REQUIRED", "Session cookie required.")
            return
        try:
            body = json.dumps(self.proxy.status_payload()).encode()
        except Exception:
            self._json(500, "STATUS_ERROR", "Runtime status is temporarily unavailable.")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle_metrics(self) -> None:
        """Live host metrics — requires session cookie + origin (like /tek/status)."""
        if not self._session_ready():
            return
        if not self._check_origin():
            self._json(403, "FORBIDDEN_ORIGIN", "Origin check failed.")
            return
        _, sid, _, _ = self.proxy.state.snapshot()
        cookie = self._get_cookie(_COOKIE_NAME)
        if not cookie or not self.proxy.verify_cookie(sid, cookie):
            self._json(401, "AUTH_REQUIRED", "Session cookie required.")
            return
        try:
            from .metrics import snapshot
            payload = snapshot()
            if self.proxy._status_provider is not None:
                runtime_status = self.proxy._status_provider() or {}
                if runtime_status.get("sentry") is not None:
                    payload["sentry"] = runtime_status["sentry"]
            body = json.dumps(payload).encode()
        except Exception:
            self._json(500, "METRICS_ERROR", "Host metrics are temporarily unavailable.")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle_terminal_upgrade(self) -> None:
        """Authenticated interactive PTY shell on the notebook host over WebSocket."""
        if not self._session_ready():
            return
        if not self._check_origin():
            self.send_response(403); self.end_headers(); return
        _, sid, _, _ = self.proxy.state.snapshot()
        cookie = self._get_cookie(_COOKIE_NAME)
        if not cookie or not self.proxy.verify_cookie(sid, cookie):
            self.send_response(401); self.send_header("WWW-Authenticate", "cookie")
            self.end_headers(); return

        # Enforce the RFC 6455 handshake before creating a shell process.
        import base64
        import hashlib
        key = self.headers.get("Sec-WebSocket-Key", "")
        try:
            decoded_key = base64.b64decode(key, validate=True)
        except Exception:
            decoded_key = b""
        connection_tokens = {
            token.strip().lower()
            for token in self.headers.get("Connection", "").split(",")
        }
        if (
            self.headers.get("Upgrade", "").lower() != "websocket"
            or self.headers.get("Sec-WebSocket-Version", "") != "13"
            or len(decoded_key) != 16
            or "upgrade" not in connection_tokens
        ):
            self.send_response(400); self.end_headers(); return

        if os.name != "posix":
            self._json(501, "TERMINAL_UNAVAILABLE", "A POSIX host is required for the sandboxed terminal.")
            return
        if not self.proxy._terminal_slots.acquire(blocking=False):
            self._json(429, "TERMINAL_BUSY", "The maximum number of terminal sessions is already active.")
            return

        from .terminal_sandbox import TerminalSandbox, TerminalSandboxError
        sandbox = None
        try:
            sandbox = TerminalSandbox()
            shell_argv = sandbox.command()
        except TerminalSandboxError as exc:
            if sandbox is not None:
                sandbox.close()
            self.proxy._terminal_slots.release()
            self._json(503, "TERMINAL_SANDBOX_UNAVAILABLE", str(exc))
            return
        except Exception:
            if sandbox is not None:
                sandbox.close()
            self.proxy._terminal_slots.release()
            self._json(503, "TERMINAL_SANDBOX_UNAVAILABLE", "The isolated terminal could not be prepared.")
            return

        import pty
        master_fd = slave_fd = None
        try:
            master_fd, slave_fd = pty.openpty()
            _set_terminal_size(master_fd, 30, 100)
            # Do not inherit provider credentials or TEN secrets into commands.
            proc = _subproc.Popen(
                shell_argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                close_fds=True,
                start_new_session=True,
            )
            os.close(slave_fd)
            slave_fd = None
        except Exception:
            if master_fd is not None:
                os.close(master_fd)
            if slave_fd is not None:
                os.close(slave_fd)
            sandbox.close()
            self.proxy._terminal_slots.release()
            self._json(500, "TERMINAL_UNAVAILABLE", "The isolated terminal could not be started.")
            return

        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
        ).digest()).decode("ascii")
        try:
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers(); self.wfile.flush()
        except Exception:
            _terminate_process(proc)
            try:
                os.close(master_fd)
            except OSError:
                pass
            sandbox.close()
            self.proxy._terminal_slots.release()
            return

        sock = self.connection
        self.proxy._register_pipe(sock, sock)
        output_stop = _threading.Event()

        def _send_ws(data: bytes) -> None:
            try:
                # PTY output may contain arbitrary bytes; emit valid UTF-8 text
                # frames so the Tk client can decode safely without losing ANSI.
                text = data.decode("utf-8", errors="replace").encode("utf-8")
                sock.sendall(_ws_text_frame(text))
            except OSError:
                output_stop.set()

        def _pty_to_ws() -> None:
            try:
                while not output_stop.is_set():
                    readable, _, _ = select.select([master_fd], [], [], 0.25)
                    if not readable:
                        if proc.poll() is not None:
                            break
                        continue
                    try:
                        chunk = os.read(master_fd, 65536)
                    except OSError:
                        break  # Linux PTY returns EIO after the child exits.
                    if not chunk:
                        break
                    _send_ws(chunk)
            except (OSError, ValueError):
                pass
            finally:
                output_stop.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        output_thread = _threading.Thread(target=_pty_to_ws, daemon=True)
        output_thread.start()
        try:
            while not output_stop.is_set():
                hdr = _recv_exact(sock, 2)
                if hdr is None:
                    break
                fin = bool(hdr[0] & 0x80)
                opcode = hdr[0] & 0x0F
                if not fin or opcode not in (0x1, 0x2, 0x8, 0x9, 0xA):
                    break  # fragmented/unknown frames are not needed by this client
                if opcode == 0x8:
                    break
                masked = bool(hdr[1] & 0x80)
                length = hdr[1] & 0x7F
                if length == 126:
                    ext = _recv_exact(sock, 2)
                    if ext is None: break
                    length = int.from_bytes(ext, "big")
                elif length == 127:
                    ext = _recv_exact(sock, 8)
                    if ext is None: break
                    length = int.from_bytes(ext, "big")
                if length > _WS_MAX_PAYLOAD or not masked:
                    break  # enforce client masking and a strict memory bound
                mask = _recv_exact(sock, 4)
                raw = _recv_exact(sock, length)
                if mask is None or raw is None:
                    break
                payload = bytearray(raw)
                for i in range(len(payload)):
                    payload[i] ^= mask[i % 4]

                if opcode == 0x9:  # ping
                    pong = bytes([0x8A, len(payload)]) + bytes(payload)
                    sock.sendall(pong)
                    continue
                if opcode == 0xA:  # pong
                    continue
                resize = _parse_terminal_resize(bytes(payload)) if opcode == 0x1 else None
                if resize:
                    _set_terminal_size(master_fd, resize[0], resize[1], proc.pid)
                    continue
                if payload:
                    try:
                        os.write(master_fd, payload)
                    except OSError:
                        break
        except (OSError, ValueError):
            pass
        finally:
            output_stop.set()
            _terminate_process(proc)
            try:
                os.close(master_fd)
            except OSError:
                pass
            output_thread.join(timeout=1)
            sandbox.close()
            self.proxy._unregister_pipe(sock)
            self.proxy._terminal_slots.release()

    def _handle_viewer(self) -> None:
        """Serve the native viewer window's page. Requires the session cookie.

        The page embeds the derived RFB password so the window never shows a
        manual VNC password prompt. Without a valid cookie an observer who
        learns the tunnel hostname still gets nothing (not even the password).
        """
        if not self._session_ready():
            return
        _, sid, _, host = self.proxy.state.snapshot()
        cookie = self._get_cookie(_COOKIE_NAME)
        if not cookie or not self.proxy.verify_cookie(sid, cookie):
            self._json(401, "AUTH_REQUIRED", "Session cookie required.")
            return
        body, headers = render_viewer_page(self.proxy.secret, host)
        data = body.encode("utf-8")
        self.send_response(200)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _control_cookie_ok(self) -> bool:
        if not self._session_ready():
            return False
        if not self._check_origin():
            self._json(403, "FORBIDDEN_ORIGIN", "Origin check failed.")
            return False
        _, sid, _, _ = self.proxy.state.snapshot()
        cookie = self._get_cookie(_COOKIE_NAME)
        if not cookie or not self.proxy.verify_cookie(sid, cookie):
            self._json(401, "AUTH_REQUIRED", "Session cookie required.")
            return False
        return True

    def _handle_control_get(self) -> None:
        if not self._control_cookie_ok():
            return
        if self.proxy.operations is None:
            self._json(501, "CONTROL_UNAVAILABLE", "VM controls are not available.")
            return
        self._send_json(200, self.proxy.operations.status())

    def _handle_control(self) -> None:
        if not self._control_cookie_ok():
            return
        if self.proxy.operations is None:
            self._json(501, "CONTROL_UNAVAILABLE", "VM controls are not available.")
            return
        if "application/json" not in self.headers.get("Content-Type", ""):
            self._json(400, "BAD_REQUEST", "Content-Type must be application/json.")
            return
        length = _parse_content_length(self.headers.get("Content-Length"))
        if length is None:
            self._json(400, "BAD_REQUEST", "Invalid Content-Length.")
            return
        if length > 4096:
            self._json(400, "BAD_REQUEST", "Body too large.")
            return
        try:
            data = json.loads(self.rfile.read(length))
            action = str(data["action"])
        except (ValueError, KeyError, TypeError):
            self._json(400, "BAD_REQUEST", "Expected a JSON object with an action.")
            return
        try:
            result = self.proxy.operations.start(action)
        except OperationError as exc:
            status = 400 if exc.code == "UNKNOWN_ACTION" else 409
            self._json(status, exc.code, exc.message)
            return
        self._send_json(202, result)

    def _handle_provision(self) -> None:
        """One-shot, signed guest provisioning (await_guest mode only)."""
        if not self._control_cookie_ok():
            return
        if self.proxy.provision_handler is None:
            self._json(501, "PROVISION_UNAVAILABLE",
                       "This runtime is not waiting for a guest configuration.")
            return
        if not self._rate_check(f"provision:{self._client_ip()}"):
            return
        if "application/json" not in self.headers.get("Content-Type", ""):
            self._json(400, "BAD_REQUEST", "Content-Type must be application/json.")
            return
        length = _parse_content_length(self.headers.get("Content-Length"))
        if length is None:
            self._json(400, "BAD_REQUEST", "Invalid Content-Length.")
            return
        if length > MAX_BODY_BYTES:
            self._json(400, "BAD_REQUEST", "Body too large.")
            return
        body = self.rfile.read(length)
        nonce = self.headers.get("X-TEN-Nonce", "")
        signature = self.headers.get("X-TEN-Signature", "")
        try:
            timestamp = int(self.headers.get("X-TEN-Timestamp", ""))
        except ValueError:
            timestamp = 0
        if not self.proxy.verify_signed_request(timestamp, nonce, body, signature):
            self._json(401, "AUTH_FAILED", "Invalid or expired request signature.")
            return
        if not self.proxy.claim_request_nonce(nonce):
            self._json(409, "REPLAYED", "This request nonce was already used.")
            return
        try:
            payload = json.loads(body)
        except ValueError:
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        try:
            result = self.proxy.provision_handler(payload)
        except ProvisionError as exc:
            status = 409 if exc.code in (
                "ALREADY_PROVISIONED", "PROVISION_DISABLED", "PROVISION_CLOSED",
            ) else 400
            self._json(status, exc.code, exc.message)
            return
        except Exception:
            # Never echo internals, URLs, or payload data back to the caller.
            self._json(500, "PROVISION_ERROR", "Provisioning failed unexpectedly.")
            return
        self._send_json(202, result)

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ------------------------------------------------------------------ #
    # QCOW2 upload (signed, resumable, validated on completion)
    # ------------------------------------------------------------------ #

    def _signed_body(
        self, max_bytes: int, *, json_body: bool, required: bool,
        unavailable_code: str, unavailable_message: str,
    ) -> bytes | None:
        """Cookie + origin + rate limit + signature + single-use nonce."""
        if not self._control_cookie_ok():
            return None
        if not required:
            self._json(501, unavailable_code, unavailable_message)
            return None
        if not self._rate_check(f"disk:{self._client_ip()}"):
            return None
        expected = "application/json" if json_body else "application/octet-stream"
        if expected not in self.headers.get("Content-Type", ""):
            self._json(400, "BAD_REQUEST", f"Content-Type must be {expected}.")
            return None
        length = _parse_content_length(self.headers.get("Content-Length"))
        if length is None:
            self._json(400, "BAD_REQUEST", "Invalid Content-Length.")
            return None
        if length > max_bytes:
            self._json(400, "BAD_REQUEST", "Body too large.")
            return None
        body = self.rfile.read(length)
        nonce = self.headers.get("X-TEN-Nonce", "")
        signature = self.headers.get("X-TEN-Signature", "")
        try:
            timestamp = int(self.headers.get("X-TEN-Timestamp", ""))
        except ValueError:
            timestamp = 0
        role = self.proxy.verify_signed_request(timestamp, nonce, body, signature)
        if not role:
            self._json(401, "AUTH_FAILED", "Invalid or expired request signature.")
            return None
        self._signed_role = role
        if not self.proxy.claim_request_nonce(nonce):
            self._json(409, "REPLAYED", "This request nonce was already used.")
            return None
        return body

    def _disk_error(self, exc: DiskError) -> None:
        status = 409 if exc.code == "OFFSET_MISMATCH" else 400
        self._send_json(status, {
            "code": exc.code, "message": exc.message, **exc.details,
        })

    def _handle_disk(self) -> None:
        body = self._signed_body(
            MAX_BODY_BYTES, json_body=True,
            required=self.proxy.disk_store is not None,
            unavailable_code="DISK_UPLOAD_UNAVAILABLE",
            unavailable_message="This runtime does not accept disk uploads.",
        )
        if body is None:
            return
        try:
            payload = json.loads(body)
        except ValueError:
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        if not isinstance(payload, dict):
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        action = payload.get("action")
        store = self.proxy.disk_store
        try:
            if action == "begin":
                result = store.begin(
                    payload.get("name"), payload.get("size_bytes"), payload.get("sha256"),
                )
            elif action == "complete":
                result = store.complete(payload.get("upload_id", ""))
            elif action == "abort":
                store.abort(payload.get("upload_id", ""))
                result = {"aborted": True}
            else:
                self._json(400, "UNKNOWN_ACTION", "action must be begin, complete or abort.")
                return
        except DiskError as exc:
            self._disk_error(exc)
            return
        self._send_json(200, result)

    def _handle_disk_chunk(self) -> None:
        body = self._signed_body(
            MAX_CHUNK_BYTES, json_body=False,
            required=self.proxy.disk_store is not None,
            unavailable_code="DISK_UPLOAD_UNAVAILABLE",
            unavailable_message="This runtime does not accept disk uploads.",
        )
        if body is None:
            return
        upload_id = self.headers.get("X-TEN-Upload", "")
        try:
            offset = int(self.headers.get("X-TEN-Offset", "-1"))
        except ValueError:
            offset = -1
        try:
            result = self.proxy.disk_store.write_chunk(upload_id, offset, body)
        except DiskError as exc:
            self._disk_error(exc)
            return
        self._send_json(200, result)

    def _handle_disk_export(self) -> None:
        body = self._signed_body(
            MAX_BODY_BYTES, json_body=True,
            required=self.proxy.export_store is not None,
            unavailable_code="EXPORTS_UNAVAILABLE",
            unavailable_message="This runtime has no export directory to serve.",
        )
        if body is None:
            return
        try:
            payload = json.loads(body)
        except ValueError:
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        if not isinstance(payload, dict):
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        store = self.proxy.export_store
        action = payload.get("action")
        try:
            if action == "list":
                self._send_json(200, {"exports": store.list_exports()})
                return
            if action == "read":
                result = store.read(
                    payload.get("export_id", ""),
                    payload.get("offset", -1),
                    payload.get("length", 0),
                )
                self._send_bytes(
                    200, result["data"],
                    extra_headers={
                        "X-TEN-Offset": str(result["offset"]),
                        "X-TEN-Next-Offset": str(result["next_offset"]),
                        "X-TEN-Size": str(result["size_bytes"]),
                        "X-TEN-More": "1" if result["more"] else "0",
                    },
                )
                return
            if action == "delete":
                store.delete(payload.get("export_id", ""))
                self._send_json(200, {"deleted": True})
                return
        except DiskError as exc:
            status = 404 if exc.code in ("EXPORT_NOT_FOUND", "UNKNOWN_EXPORT") else 400
            self._json(status, exc.code, exc.message)
            return
        self._json(400, "UNKNOWN_ACTION", "action must be list, read or delete.")

    def _handle_apikey(self) -> None:
        """Signed API key status, recovery sync, and rotation.

        The key material is returned only over this authenticated channel and
        only to a caller that already holds a valid key. It is never logged.
        """
        body = self._signed_body(
            MAX_BODY_BYTES, json_body=True,
            required=self.proxy.key_manager is not None,
            unavailable_code="API_KEY_UNAVAILABLE",
            unavailable_message=(
                "This runtime was started with TEN_SESSION_SECRET (legacy "
                "session-secret mode) and manages no API key. Restart it "
                "without that environment variable to enable API-key rotation."
            ),
        )
        if body is None:
            return
        try:
            payload = json.loads(body)
        except ValueError:
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        if not isinstance(payload, dict):
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        action = payload.get("action")
        manager = self.proxy.key_manager
        role = getattr(self, "_signed_role", "current")
        try:
            if action == "status":
                result = manager.metadata()
            elif action == "sync":
                # Recovery after a dropped rotation: the caller proved it holds
                # the current key or the previous one inside its grace window.
                result = {
                    **manager.metadata(),
                    "secret": encode_api_key(manager.record.key),
                }
            elif action == "rotate":
                rotated = self.proxy.rotate_api_key()
                result = {
                    **rotated["metadata"],
                    "storage": manager.capabilities,
                    "secret": rotated["secret"],
                }
            else:
                self._json(400, "UNKNOWN_ACTION", "action must be status, sync or rotate.")
                return
        except Exception:
            # Never echo internals (or key material) back to the caller.
            self._json(500, "API_KEY_ERROR", "The API key operation failed.")
            return
        result["authenticated_with"] = role
        self._send_json(200, result)

    def _send_bytes(self, code: int, data: bytes, *, extra_headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _handle_snapshots(self) -> None:
        body = self._signed_body(
            MAX_BODY_BYTES, json_body=True,
            required=self.proxy.snapshot_handler is not None,
            unavailable_code="SNAPSHOTS_UNAVAILABLE",
            unavailable_message="This session has no QCOW2 disk to snapshot.",
        )
        if body is None:
            return
        try:
            payload = json.loads(body)
        except ValueError:
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        if not isinstance(payload, dict):
            self._json(400, "BAD_REQUEST", "Expected a JSON object.")
            return
        try:
            result = self.proxy.snapshot_handler(payload)
        except SnapshotError as exc:
            status = 400
            if exc.code == "SNAPSHOT_NOT_FOUND":
                status = 404
            elif exc.code in (
                "SNAPSHOT_VM_RUNNING", "SNAPSHOT_ACTIVE",
                "SNAPSHOT_DEPENDENTS", "SNAPSHOT_EXISTS",
            ):
                status = 409
            self._json(status, exc.code, exc.message)
            return
        self._send_json(200, result)

    def _handle_descriptor(self) -> None:
        if not self._session_ready():
            return
        # Read session_id and descriptor_json from a single consistent snapshot.
        ready, sid, desc_json, _ = self.proxy.state.snapshot()
        if not ready:   # re-check under lock (belt-and-suspenders)
            self._json(503, "NOT_READY", "Session is initializing.")
            return

        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            self._json(401, "AUTH_REQUIRED", "Bearer token required.")
            return
        token = auth[7:]
        if not self.proxy.verify_descriptor(token):
            self._json(401, "AUTH_FAILED", "Invalid descriptor token.")
            return

        body = desc_json.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle_auth(self) -> None:
        if not self._session_ready():
            return
        ip = self._client_ip()
        if not self._rate_check(f"auth:{ip}"):
            return
        if not self._check_origin():
            self._json(403, "FORBIDDEN_ORIGIN", "Origin check failed.")
            return
        ct = self.headers.get("Content-Type", "")
        if "application/json" not in ct:
            self._json(400, "BAD_REQUEST", "Content-Type must be application/json.")
            return
        length = _parse_content_length(self.headers.get("Content-Length"))
        if length is None:
            self._json(400, "BAD_REQUEST", "Invalid Content-Length.")
            return
        if length > 4096:
            self._json(400, "BAD_REQUEST", "Body too large.")
            return
        try:
            data  = json.loads(self.rfile.read(length))
            token = str(data.get("token", ""))
        except Exception:
            self._json(400, "BAD_REQUEST", "Invalid JSON body.")
            return
        if not self.proxy.verify_auth(token):
            self._json(401, "AUTH_FAILED", "Invalid or expired auth token.")
            return
        _, sid, _, _ = self.proxy.state.snapshot()
        self._issue_cookie(sid)

    def _handle_kickoff(self, token: str, qs: dict | None = None) -> None:
        if not self._session_ready():
            return
        ip = self._client_ip()
        if not self._rate_check(f"kickoff:{ip}"):
            return
        p = self.proxy
        qs = qs or {}
        if "k" in qs:
            # v2: every URL carries its own timestamp + nonce + token and works ONCE,
            # so the controller can mint a fresh URL for each open / reconnect.
            try:
                ts, nonce, k = int(qs["ts"][0]), qs["n"][0], qs["k"][0]
            except (KeyError, IndexError, ValueError):
                self._json(401, "AUTH_FAILED", "Malformed kickoff URL.")
                return
            if not p.verify_kickoff_v2(ts, nonce, k):
                self._json(401, "AUTH_FAILED", "Invalid or expired kickoff URL.")
                return
            if not p.claim_kickoff(ts, nonce):
                self._json(410, "AUTH_FAILED", "Kickoff URL already used.")
                return
            _, sid, _, _ = p.state.snapshot()
            self._issue_cookie(sid, redirect=VIEWER_PATH)
            return
        if not p.verify_kickoff(token):
            self._json(401, "AUTH_FAILED", "Invalid kickoff token.")
            return
        # Verify first (unauthenticated clients cannot flip the flag), then
        # claim atomically: the old check-then-set raced across the
        # threaded handler and let one token issue several cookies.
        if not p.claim_legacy_kickoff():
            self._json(410, "AUTH_FAILED", "Kickoff token already used.")
            return
        _, sid, _, _ = p.state.snapshot()
        self._issue_cookie(sid, redirect=VIEWER_PATH)

    def _handle_ws_upgrade(self) -> None:
        if not self._session_ready():
            return
        if not self._check_origin():
            self.send_response(403)
            self.end_headers()
            return

        ready, sid, _, _ = self.proxy.state.snapshot()
        cookie = self._get_cookie(_COOKIE_NAME)
        if not cookie or not self.proxy.verify_cookie(sid, cookie):
            self.send_response(401)
            self.send_header("WWW-Authenticate", "cookie")
            self.end_headers()
            return

        try:
            backend = socket.create_connection((_BACKEND_HOST, _BACKEND_PORT), timeout=5)
        except OSError:
            self.send_response(502)
            self.end_headers()
            return

        # Forward the upgrade request to websockify
        lines = [f"GET {self.path} HTTP/1.1\r\n"]
        for k, v in self.headers.items():
            if k.lower() == "host":
                lines.append(f"Host: {_BACKEND_HOST}:{_BACKEND_PORT}\r\n")
            else:
                lines.append(f"{k}: {v}\r\n")
        lines.append("\r\n")
        backend.sendall("".join(lines).encode())

        # Read backend 101 response
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = backend.recv(4096)
            if not chunk:
                backend.close()
                self.send_response(502)
                self.end_headers()
                return
            resp += chunk

        if not _is_websocket_upgrade_response(resp):
            backend.close()
            self.send_response(502)
            self.end_headers()
            return
        backend.settimeout(None)

        # Auth is verified and the backend accepted the upgrade — now relay 101.
        sep = resp.index(b"\r\n\r\n") + 4
        self.wfile.write(resp[:sep])
        self.wfile.flush()

        leftover = resp[sep:]
        if leftover:
            try:
                self.connection.sendall(leftover)
            except OSError:
                backend.close()
                return

        client_sock = self.connection
        self.proxy._register_pipe(client_sock, backend)
        try:
            _pipe(client_sock, backend)
        finally:
            self.proxy._unregister_pipe(client_sock)

    def _serve_static(self, path: str) -> None:
        if ".." in path:
            self.send_error(400)
            return
        if path in ("/", ""):
            path = "/vnc.html"
        file_path = _NOVNC_ROOT / path.lstrip("/")
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404)
            return
        data = file_path.read_bytes()
        mt, _ = mimetypes.guess_type(str(file_path))
        self.send_response(200)
        self.send_header("Content-Type", mt or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------------ #
    # Helpers                                                              #
    # ------------------------------------------------------------------ #

    def _check_origin(self) -> bool:
        if self.headers.get("Sec-Fetch-Site", "") == "cross-site":
            return False
        origin = self.headers.get("Origin", "")
        host   = self.proxy.state.tunnel_host
        allowed = {f"https://{host}"}
        if host.split(":", 1)[0] in ("127.0.0.1", "localhost"):
            allowed.add(f"http://{host}")
        if origin and host and origin not in allowed:
            return False
        return True

    def _get_cookie(self, name: str) -> str | None:
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k.strip() == name:
                return v.strip()
        return None

    def _issue_cookie(self, session_id: str, redirect: str | None = None) -> None:
        expiry = int(time.time()) + _COOKIE_TTL
        cv = make_cookie_value(self.proxy.secret, session_id, expiry)
        cookie_header = (
            f"{_COOKIE_NAME}={cv}; HttpOnly; Secure; SameSite=Strict; "
            f"Path=/; Max-Age={_COOKIE_TTL}"
        )
        if redirect:
            # The kickoff URL is a credential: never cache it and never let it
            # travel onward as a Referer when the window follows the redirect.
            self.send_response(302)
            self.send_header("Location", redirect)
            self.send_header("Set-Cookie", cookie_header)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
        else:
            self.send_response(204)
            self.send_header("Set-Cookie", cookie_header)
            self.end_headers()

    def _json(self, code: int, error_code: str, message: str) -> None:
        body = json.dumps({"code": error_code, "message": message}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


# ======================================================================
# Bidirectional socket pipe
# ======================================================================

def _pipe(a: socket.socket, b: socket.socket) -> None:
    """Bidirectional pipe. Blocks until both directions close.

    Each direction reads through ``select()`` with a short timeout and
    re-checks ``fileno()`` on both sockets.  A plain ``close()`` from
    another thread (stop(), expiry, caller teardown) never wakes a blocked
    ``recv()`` on POSIX — the descriptor only disappears from the closing
    thread — so relying on ``recv()`` alone leaks pipe threads on Linux.
    The timeout loop observes the closed descriptor and terminates.
    """

    def _fwd(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                # Another thread may close either socket at any moment.
                if src.fileno() < 0 or dst.fileno() < 0:
                    break
                try:
                    readable, _, _ = select.select([src], [], [], 0.2)
                except (OSError, ValueError):
                    break  # descriptor closed underneath us
                if not readable:
                    continue
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threads = [
        threading.Thread(target=_fwd, args=(a, b), daemon=True),
        threading.Thread(target=_fwd, args=(b, a), daemon=True),
    ]
    for t in threads:
        t.start()
    # Wait for both directions, but stop waiting as soon as either socket
    # is closed externally so the caller is never blocked by a lost wakeup.
    while any(t.is_alive() for t in threads):
        if a.fileno() < 0 or b.fileno() < 0:
            break
        for t in threads:
            t.join(timeout=0.1)
    for sock in (a, b):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    for t in threads:
        t.join(timeout=1.0)


# ======================================================================
# HTTP Server
# ======================================================================

class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, proxy: "AuthProxy") -> None:
        self._proxy = proxy
        super().__init__(("127.0.0.1", _PROXY_PORT), _Handler)

    # finish_request uses the default socketserver implementation.
    # _Handler.proxy is a property that reads self.server._proxy,
    # which is set in _Server.__init__ before any handler is created.


# ======================================================================
# AuthProxy — public interface
# ======================================================================

_PIPE_DRAIN_S = 0.5   # seconds to wait for pipe threads after closing sockets


class AuthProxy:
    def __init__(
        self,
        secret: bytes,
        session_id: str = "pending",
        descriptor_json: str = "{}",
        tunnel_host: str = "",
        status_provider=None,
        on_viewer_change=None,
        operations=None,
        trust_forwarded_ip: bool = True,
        key_manager=None,
    ) -> None:
        self._secret      = secret
        self._key_manager = key_manager
        self.trust_forwarded_ip = bool(trust_forwarded_ip)
        self.state        = _SessionState()
        self.kickoff_used = False
        self._status_provider = status_provider
        self._on_viewer_change = on_viewer_change
        self.operations = operations
        # Set by the session only in await_guest mode; None disables the route.
        self.provision_handler = None
        # QCOW2 upload store; None disables the disk routes entirely.
        self.disk_store = None
        # Exported disks available for download; None disables that route.
        self.export_store = None
        # Disk-snapshot handler; None when the session has no disk.
        self.snapshot_handler = None
        self._expires_at: float | None = None
        self._used_kickoffs: dict[tuple[int, str], float] = {}
        self._used_request_nonces: dict[str, float] = {}
        self._kickoff_lock = threading.Lock()
        self.rate_limiter = _RateLimiter(max_attempts=10, window_s=300)

        # Active WebSocket pipe sockets
        self._active_pipes: list[tuple[socket.socket, socket.socket]] = []
        self._pipes_lock = threading.Lock()
        # Bound concurrent interactive shells to limit authenticated resource abuse.
        self._terminal_slots = threading.BoundedSemaphore(2)

        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ #
    # API key ring: the current key, plus the previous one during grace.
    # ------------------------------------------------------------------ #

    @property
    def secret(self) -> bytes:
        """The CURRENT key. Derived tokens always use the newest key."""
        if self._key_manager is not None:
            return self._key_manager.record.key
        return self._secret

    @secret.setter
    def secret(self, value: bytes) -> None:
        self._secret = value

    @property
    def key_manager(self):
        return self._key_manager

    def _accepted_roles(self) -> tuple[tuple[str, bytes], ...]:
        """(role, key) pairs that may authenticate right now.

        The current key counts only while its record is active and the TTL has
        not elapsed — expiry is enforced here, not merely reported — and the
        previous key only inside its grace window. Mirrors
        ``KeyManager.accepts``; single source for both candidates and roles.
        """
        if self._key_manager is None:
            return (("current", self._secret),)
        record = self._key_manager.record
        if record.status != "active":
            return ()
        now = time.time()
        roles: list[tuple[str, bytes]] = []
        if now < record.expires_at:
            roles.append(("current", record.key))
        if record.previous_key is not None and now < record.grace_until:
            roles.append(("previous", record.previous_key))
        return tuple(roles)

    def candidate_secrets(self) -> tuple[bytes, ...]:
        """Keys accepted right now: current (active, unexpired) + previous in grace."""
        return tuple(secret for _role, secret in self._accepted_roles())

    def _role_for(self, verify, *args) -> str | None:
        for role, secret in self._accepted_roles():
            if verify(secret, *args):
                return role
        return None

    def verify_cookie(self, session_id: str, cookie: str) -> bool:
        return self._role_for(verify_cookie_value, session_id, cookie) is not None

    def verify_signed_request(self, timestamp, nonce, body, signature) -> str | None:
        return self._role_for(verify_request, timestamp, nonce, body, signature)

    def verify_descriptor(self, token: str) -> bool:
        return self._role_for(verify_descriptor_token, token) is not None

    def verify_auth(self, token: str) -> bool:
        return self._role_for(verify_auth_token, token) is not None

    def verify_kickoff(self, token: str) -> bool:
        return self._role_for(verify_kickoff_token, token) is not None

    def verify_kickoff_v2(self, ts: int, nonce: str, token: str) -> bool:
        return self._role_for(verify_kickoff_v2, ts, nonce, token) is not None

    def rotate_api_key(self) -> dict:
        """Rotate and return metadata plus the new key, for the signed caller."""
        record = self._key_manager.rotate()
        return {"metadata": record.metadata(), "secret": encode_api_key(record.key)}

    # ------------------------------------------------------------------ #

    def claim_kickoff(self, ts: int, nonce: str, ttl_s: int = 900) -> bool:
        """Atomically mark a (ts, nonce) kickoff URL as used; False if it was used before.

        Called only AFTER the HMAC verified, so unauthenticated clients cannot grow the table.
        """
        now = time.time()
        with self._kickoff_lock:
            for key, seen in list(self._used_kickoffs.items()):
                if now - seen > ttl_s:
                    del self._used_kickoffs[key]
            if (ts, nonce) in self._used_kickoffs:
                return False
            self._used_kickoffs[(ts, nonce)] = now
            return True

    def claim_request_nonce(self, nonce: str, ttl_s: int = 600) -> bool:
        """Atomically consume a signed-request nonce; False on replay.

        Called only AFTER the HMAC verified, so unauthenticated clients cannot
        grow the table.
        """
        now = time.time()
        with self._kickoff_lock:
            for key, seen in list(self._used_request_nonces.items()):
                if now - seen > ttl_s:
                    del self._used_request_nonces[key]
            if nonce in self._used_request_nonces:
                return False
            self._used_request_nonces[nonce] = now
            return True

    def claim_legacy_kickoff(self) -> bool:
        """Atomically mark the legacy single-use kickoff token as used.

        Called only AFTER the HMAC verified, so unauthenticated clients
        cannot consume the token.  The previous check-then-set on
        ``kickoff_used`` was racy across handler threads.
        """
        with self._kickoff_lock:
            if self.kickoff_used:
                return False
            self.kickoff_used = True
            return True

    def mark_ready(
        self, session_id: str, descriptor_json: str, tunnel_host: str
    ) -> None:
        """Atomically publish session credentials and the optional expiry."""
        expires_at = None
        try:
            raw_expiry = json.loads(descriptor_json).get("expires_at")
            if raw_expiry:
                from datetime import datetime
                expires_at = datetime.fromisoformat(
                    str(raw_expiry).replace("Z", "+00:00")
                ).timestamp()
        except (ValueError, TypeError, json.JSONDecodeError):
            expires_at = None
        self._expires_at = expires_at
        self.state.mark_ready(session_id, descriptor_json, tunnel_host)

    def is_expired(self) -> bool:
        return self._expires_at is not None and time.time() > self._expires_at

    def expire_if_needed(self) -> bool:
        """Close live display pipes as soon as the session expires."""
        if not self.is_expired():
            return False
        self._close_active_pipes()
        return True

    def _close_active_pipes(self) -> None:
        with self._pipes_lock:
            for client_sock, backend_sock in self._active_pipes:
                for sock in (client_sock, backend_sock):
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    try:
                        sock.close()
                    except OSError:
                        pass
            self._active_pipes.clear()

    def status_payload(self) -> dict:
        if self._status_provider is not None:
            return self._status_provider()
        ready, sid, _, _ = self.state.snapshot()
        return {"state": "ready" if ready else "initializing", "session_id": sid}

    @property
    def viewer_count(self) -> int:
        with self._pipes_lock:
            return len(self._active_pipes)

    def start(self) -> None:
        self._server = _Server(self)
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Close active WebSocket connections, then stop the HTTP server."""
        # 1. Force-close all tracked pipe sockets.
        self._close_active_pipes()

        # 2. Brief pause: let _pipe() threads notice the closed sockets,
        #    call t.join(timeout=2.0), and exit cleanly before server.shutdown().
        time.sleep(_PIPE_DRAIN_S)

        # 3. Stop serving AND release the listening socket. shutdown() alone leaves
        #    the port bound, so a later start() in the same process fails with
        #    "Address already in use".
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    # ------------------------------------------------------------------ #

    def _register_pipe(
        self, client: socket.socket, backend: socket.socket
    ) -> None:
        with self._pipes_lock:
            self._active_pipes.append((client, backend))
            count = len(self._active_pipes)
        if self._on_viewer_change is not None:
            self._on_viewer_change(count)

    def _unregister_pipe(self, client: socket.socket) -> None:
        with self._pipes_lock:
            self._active_pipes = [
                (c, b) for c, b in self._active_pipes if c is not client
            ]
            count = len(self._active_pipes)
        if self._on_viewer_change is not None:
            self._on_viewer_change(count)
