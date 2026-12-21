"""Unit tests for the terminal WebSocket framing helpers (V9 audit).

Root causes covered:
  * _ws_text_frame raised OverflowError for payloads >= 64 KiB
    (2-byte length field only) and killed the terminal output stream.
  * The receive loop used single sock.recv(n) calls: partial reads
    truncated pasted input to bash and mis-parsed split headers, and an
    unbounded frame length could allocate arbitrary memory.
"""
from __future__ import annotations

import os
import socket
import sys
import threading

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent.parent))
from tek_runtime.authproxy import (
    _Handler,
    _is_websocket_upgrade_response,
    _recv_exact,
    _terminate_process,
    _ws_text_frame,
    _WS_MAX_PAYLOAD,
    _parse_terminal_resize,
    _set_terminal_size,
    AuthProxy,
)
from tek_runtime.crypto import generate_secret, make_cookie_value


class TestWsTextFrame:
    def test_small_frame_two_byte_header(self):
        frame = _ws_text_frame(b"hello")
        assert frame[0] == 0x81            # FIN + text
        assert frame[1] == 5
        assert frame[2:] == b"hello"

    def test_medium_frame_four_byte_header(self):
        payload = b"x" * 300
        frame = _ws_text_frame(payload)
        assert frame[1] == 126
        length = int.from_bytes(frame[2:4], "big")
        assert length == 300
        assert frame[4:] == payload

    def test_large_frame_eight_byte_header_no_overflow(self):
        """REGRESSION: >= 64 KiB output must not raise OverflowError."""
        payload = b"y" * 70000
        frame = _ws_text_frame(payload)          # old code raised here
        assert frame[1] == 127
        length = int.from_bytes(frame[2:10], "big")
        assert length == 70000
        assert frame[10:] == payload

    def test_exact_65535_boundary(self):
        frame = _ws_text_frame(b"z" * 65535)
        assert frame[1] == 126
        assert int.from_bytes(frame[2:4], "big") == 65535


class TestRecvExact:
    def test_reads_exact_number_of_bytes_across_chunks(self):
        """REGRESSION: a split message must be reassembled, not truncated."""
        a, b = socket.socketpair()
        try:
            def sender():
                b.sendall(b"1234")
                b.sendall(b"5678")
            t = threading.Thread(target=sender)
            t.start()
            data = _recv_exact(a, 8)
            t.join()
            assert data == b"12345678"
        finally:
            a.close(); b.close()

    def test_returns_none_when_peer_closes_early(self):
        a, b = socket.socketpair()
        try:
            b.sendall(b"abc")
            b.close()
            assert _recv_exact(a, 10) is None
        finally:
            a.close()

    def test_zero_bytes_returns_empty(self):
        a, b = socket.socketpair()
        try:
            assert _recv_exact(a, 0) == b""
        finally:
            a.close()


def test_payload_cap_is_defined():
    assert _WS_MAX_PAYLOAD >= 65536      # must at least allow a full medium frame
    assert _WS_MAX_PAYLOAD <= 16 * 1024 * 1024


def test_terminal_resize_control_is_bounded():
    assert _parse_terminal_resize(b"\x00TEN/1/RESIZE:30:100") == (30, 100)
    assert _parse_terminal_resize(b"\x00TEN/1/RESIZE:1:999999") is None
    assert _parse_terminal_resize(b"echo hello") is None


@pytest.mark.skipif(os.name != "posix", reason="PTY resize uses POSIX fcntl/termios")
def test_pty_resize_sets_kernel_winsize(monkeypatch):
    import fcntl
    import struct
    import termios
    calls = []
    monkeypatch.setattr(fcntl, "ioctl", lambda fd, request, data: calls.append((fd, request, data)))
    _set_terminal_size(7, 40, 120)
    assert calls == [(7, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))]


def test_backend_must_return_a_real_websocket_upgrade():
    assert _is_websocket_upgrade_response(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
    assert not _is_websocket_upgrade_response(b"HTTP/1.1 200 OK\r\n\r\n")
    assert not _is_websocket_upgrade_response(b"HTTP/1.1 401 Unauthorized\r\n\r\n")
    assert not _is_websocket_upgrade_response(b"garbage")


@pytest.mark.skipif(os.name != "posix", reason="Interactive PTY terminal requires a POSIX host")
def test_authenticated_terminal_runs_commands_in_an_interactive_pty(monkeypatch):
    import time
    import websocket

    # Exercise PTY/WebSocket behavior independently of Bubblewrap availability.
    class TestSandbox:
        def command(self):
            return ["/bin/bash", "--norc", "--noprofile", "-i"]
        def close(self):
            pass
    monkeypatch.setattr("tek_runtime.terminal_sandbox.TerminalSandbox", TestSandbox)

    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("auth proxy port 6080 is busy")

    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.start()
    proxy.mark_ready("s_TERMINALPTY", "{}", "host.local")
    cookie = make_cookie_value(secret, "s_TERMINALPTY", int(time.time()) + 900)
    ws = None
    try:
        ws = websocket.create_connection(
            "ws://127.0.0.1:6080/tek/terminal",
            cookie=f"tek_session={cookie}",
            origin="https://host.local",
            timeout=3,
        )
        ws.send("\x00TEN/1/RESIZE:40:120")
        ws.send("echo PTY_COMMAND_OK\n")
        output = ""
        deadline = time.monotonic() + 5
        while "PTY_COMMAND_OK" not in output and time.monotonic() < deadline:
            output += ws.recv()
        assert "PTY_COMMAND_OK" in output

        ws.send("read -p 'VALUE?' value; echo PTY_READ_OK:$value\n")
        output = ""
        deadline = time.monotonic() + 5
        while "VALUE?" not in output and time.monotonic() < deadline:
            output += ws.recv()
        assert "VALUE?" in output
        ws.send("confirmed\n")
        deadline = time.monotonic() + 5
        while "PTY_READ_OK:confirmed" not in output and time.monotonic() < deadline:
            output += ws.recv()
        assert "PTY_READ_OK:confirmed" in output
    finally:
        if ws is not None:
            ws.close()
        proxy.stop()


@pytest.mark.skipif(os.name != "posix", reason="Interactive PTY terminal requires a POSIX host")
def test_terminal_limits_concurrent_authenticated_shells(monkeypatch):
    import time
    import websocket

    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("auth proxy port 6080 is busy")

    class TestSandbox:
        def command(self):
            return ["/bin/bash", "--norc", "--noprofile", "-i"]
        def close(self):
            pass
    monkeypatch.setattr("tek_runtime.terminal_sandbox.TerminalSandbox", TestSandbox)

    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.start()
    proxy.mark_ready("s_TERMINALLIMIT", "{}", "host.local")
    cookie = make_cookie_value(secret, "s_TERMINALLIMIT", int(time.time()) + 900)
    kwargs = {
        "cookie": f"tek_session={cookie}", "origin": "https://host.local", "timeout": 3,
    }
    sessions = []
    try:
        sessions.append(websocket.create_connection("ws://127.0.0.1:6080/tek/terminal", **kwargs))
        sessions.append(websocket.create_connection("ws://127.0.0.1:6080/tek/terminal", **kwargs))
        with pytest.raises(websocket.WebSocketBadStatusException) as exc:
            websocket.create_connection("ws://127.0.0.1:6080/tek/terminal", **kwargs)
        assert exc.value.status_code == 429
        sessions[0].close()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if proxy._terminal_slots.acquire(blocking=False):
                proxy._terminal_slots.release()
                break
            time.sleep(0.05)
        else:
            pytest.fail("closing a terminal did not release its concurrency slot")
        replacement = websocket.create_connection("ws://127.0.0.1:6080/tek/terminal", **kwargs)
        sessions.append(replacement)
    finally:
        for ws in sessions:
            try:
                ws.close()
            except Exception:
                pass
        proxy.stop()


@pytest.mark.skipif(os.name != "posix", reason="Interactive PTY terminal requires a POSIX host")
def test_terminal_fails_closed_when_sandbox_is_unavailable(monkeypatch):
    import time
    import websocket
    from tek_runtime.terminal_sandbox import TerminalSandboxError

    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("auth proxy port 6080 is busy")

    class UnavailableSandbox:
        def __init__(self):
            raise TerminalSandboxError("sandbox unavailable")

    monkeypatch.setattr("tek_runtime.terminal_sandbox.TerminalSandbox", UnavailableSandbox)
    monkeypatch.setattr(
        "tek_runtime.authproxy._subproc.Popen",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("direct shell must not spawn")),
    )
    secret = generate_secret()
    proxy = AuthProxy(secret=secret)
    proxy.start()
    proxy.mark_ready("s_TERMINALFAIL", "{}", "host.local")
    cookie = make_cookie_value(secret, "s_TERMINALFAIL", int(time.time()) + 900)
    try:
        with pytest.raises(websocket.WebSocketBadStatusException) as exc:
            websocket.create_connection(
                "ws://127.0.0.1:6080/tek/terminal",
                cookie=f"tek_session={cookie}", origin="https://host.local", timeout=3,
            )
        assert exc.value.status_code == 503
    finally:
        proxy.stop()


@pytest.mark.skipif(os.name != "posix", reason="Interactive PTY terminal requires a POSIX host")
def test_handshake_failure_terminates_the_spawned_terminal(monkeypatch):
    import time
    from types import SimpleNamespace

    class TestSandbox:
        def command(self):
            return ["/bin/bash", "--norc", "--noprofile", "-i"]
        def close(self):
            pass
    monkeypatch.setattr("tek_runtime.terminal_sandbox.TerminalSandbox", TestSandbox)

    proxy = AuthProxy(secret=generate_secret())
    proxy.mark_ready("s_TERMINAL", "{}", "host.local")
    cookie = make_cookie_value(proxy.secret, "s_TERMINAL", int(time.time()) + 900)

    class Proc:
        def __init__(self):
            self.terminated = False
            self.returncode = None
        def poll(self):
            return self.returncode
        def terminate(self):
            self.terminated = True
            self.returncode = 0
        def wait(self, timeout=None):
            return self.returncode

    proc = Proc()
    monkeypatch.setattr("tek_runtime.authproxy._subproc.Popen", lambda *a, **k: proc)
    handler = object.__new__(_Handler)
    handler.server = SimpleNamespace(_proxy=proxy)
    handler.headers = {
        "Cookie": f"tek_session={cookie}",
        "Origin": "https://host.local",
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
    }
    handler.send_response = lambda code: None
    handler.send_header = lambda key, value: None
    handler.end_headers = lambda: (_ for _ in ()).throw(OSError("client disconnected"))

    handler._handle_terminal_upgrade()
    assert proc.terminated, "terminal bash survived a failed WebSocket handshake"


def test_terminal_process_is_reaped_after_escalation():
    import subprocess

    class Stubborn:
        def __init__(self):
            self.terminated = False
            self.killed = False
            self.waits = []
            self.returncode = None
        def poll(self):
            return self.returncode
        def terminate(self):
            self.terminated = True
        def kill(self):
            self.killed = True
            self.returncode = -9
        def wait(self, timeout=None):
            self.waits.append(timeout)
            if not self.killed:
                raise subprocess.TimeoutExpired("bash", timeout)
            return self.returncode

    proc = Stubborn()
    _terminate_process(proc)
    assert proc.terminated and proc.killed
    assert proc.waits == [2, 2]
