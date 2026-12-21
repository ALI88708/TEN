"""Authenticated remote host shell over WebSocket Secure (TLS) and a PTY."""
from __future__ import annotations

import queue
import re
import ssl
import threading
import tkinter as tk
from tkinter import scrolledtext

from tek_controller import theme

P = theme.PALETTE
_RESIZE = "\x00TEN/1/RESIZE:30:100"
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\\\))")

try:
    import websocket as _ws
    _WS_AVAILABLE = True
except ImportError:
    _WS_AVAILABLE = False


class TerminalWindow(tk.Toplevel):
    """Small SSH-like host shell client (not an SSH protocol implementation).

    The runtime authenticates the short-lived session cookie and runs an
    interactive Bash attached to a PTY. The normal remote connection is WSS
    with certificate verification; the localhost ws:// URL is test-only.
    """

    def __init__(self, master, *, tunnel_host: str, session_cookie: str, url: str | None = None):
        super().__init__(master)
        self.title("TEN — Remote Runtime Terminal")
        self.geometry("900x560")
        self.configure(bg=P["bg"])
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._host = tunnel_host
        self._cookie = session_cookie
        self._url = url
        self._ws = None
        self._q: queue.Queue = queue.Queue()
        self._done = False
        self._hist: list[str] = []
        self._hidx = -1
        self._build()
        self._connect()

    def _build(self):
        hdr = tk.Frame(self, bg=P["panel"], height=38)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(
            hdr, text="REMOTE RUNTIME — ISOLATED LINUX SHELL · WSS/TLS",
            bg=P["panel"], fg=P["muted"], font=theme.fonts().mono_font(8, "bold"),
        ).pack(side="left", padx=12)
        self._st = tk.Label(
            hdr, text="Connecting…", bg=P["panel"], fg=P["muted"],
            font=theme.fonts().ui_font(8),
        )
        self._st.pack(side="right", padx=12)
        tk.Button(
            hdr, text="Disconnect", command=self._disconnect, bg=P["surface_alt"],
            fg=P["text"], relief="flat", padx=8, pady=2, font=theme.fonts().ui_font(8),
        ).pack(side="right", padx=(0, 8))

        self._out = scrolledtext.ScrolledText(
            self, bg="#0d1117", fg="#c9d1d9", insertbackground="#c9d1d9",
            font=("Courier New", 10), relief="flat", bd=0, padx=10, pady=10,
            state="disabled", wrap="none",
        )
        self._out.pack(fill="both", expand=True)

        note = tk.Label(
            self,
            text="Runs inside a restricted sandbox: workspace only, temporary /tmp, no network or host-system access.",
            bg=P["panel"], fg=P["muted"], anchor="w", padx=10,
            font=theme.fonts().ui_font(8),
        )
        note.pack(fill="x")

        bot = tk.Frame(self, bg=P["panel"], height=40)
        bot.pack(fill="x", side="bottom")
        bot.pack_propagate(False)
        tk.Label(
            bot, text="$ ", bg=P["panel"], fg="#58a6ff",
            font=("Courier New", 10, "bold"),
        ).pack(side="left", padx=(10, 0))
        self._inp = tk.Entry(
            bot, bg="#0d1117", fg="#c9d1d9", insertbackground="#c9d1d9",
            relief="flat", font=("Courier New", 10),
        )
        self._inp.pack(side="left", fill="x", expand=True, ipady=6)
        self._inp.bind("<Return>", self._send)
        self._inp.bind("<Up>", self._hprev)
        self._inp.bind("<Down>", self._hnext)
        self._inp.bind("<Control-c>", self._interrupt)
        self._inp.focus_set()
        tk.Button(
            bot, text="Ctrl+C", command=self._interrupt, bg=P["surface_alt"],
            fg=P["text"], relief="flat", padx=8, pady=2, font=theme.fonts().ui_font(8),
        ).pack(side="right", padx=(0, 6))
        tk.Button(
            bot, text="Send", command=self._send, bg=P["surface_alt"], fg=P["text"],
            relief="flat", padx=10, pady=2, font=theme.fonts().ui_font(8),
        ).pack(side="right", padx=(0, 8))
        self._poll()

    def _connect(self):
        if not _WS_AVAILABLE:
            self._append("[ERROR] websocket-client is missing; reinstall the Controller package.\n")
            self._st.configure(text="Missing: websocket-client", fg=P.get("danger", "#ff6b6b"))
            return

        target = self._url or f"wss://{self._host}/tek/terminal"
        ctx = ssl.create_default_context()  # validates CA and hostname; never disable verification
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_alpn_protocols(["http/1.1"])

        def _opened(ws):
            self._q.put("[Secure session connected. Sandbox is active; network is disabled.]\n")
            self._q.put(("status", "Connected", True))
            try:
                ws.send(_RESIZE)
            except Exception:
                pass

        self._ws = _ws.WebSocketApp(
            target,
            header={"Cookie": f"tek_session={self._cookie}"},
            on_open=_opened,
            on_message=lambda ws, msg: self._q.put(
                msg if isinstance(msg, str) else bytes(msg).decode(errors="replace")
            ),
            on_error=lambda ws, exc: (
                self._q.put(f"\n[Connection error: {exc}]\n"),
                self._q.put(("status", "Error", False)),
            ),
            on_close=lambda ws, code, msg: (
                None if self._done else (
                    self._q.put("\n[Connection closed]\n"),
                    self._q.put(("status", "Disconnected", False)),
                )
            ),
        )
        # `origin=` prevents duplicate Origin headers; WSS encrypts the remote
        # connection and the default SSLContext verifies the server certificate.
        threading.Thread(
            target=self._ws.run_forever,
            kwargs={"sslopt": {"context": ctx}, "origin": f"https://{self._host}"},
            daemon=True,
        ).start()

    def _send(self, event=None):
        command = self._inp.get()
        if not command.strip():
            return "break" if event else None
        self._hist.append(command)
        self._hidx = len(self._hist)
        self._inp.delete(0, "end")
        if self._ws:
            try:
                self._ws.send(command + "\n")
            except Exception as exc:
                self._append(f"[SEND ERROR] {exc}\n")
        return "break" if event else None

    def _interrupt(self, event=None):
        if self._ws:
            try:
                self._ws.send("\x03")
            except Exception as exc:
                self._append(f"[SEND ERROR] {exc}\n")
        return "break" if event else None

    def _disconnect(self):
        if self._ws:
            self._ws.close()
        self._st.configure(text="Disconnected", fg=P["muted"])

    def _poll(self):
        try:
            while True:
                item = self._q.get_nowait()
                if isinstance(item, tuple):
                    _, text, ok = item
                    self._st.configure(text=text, fg=P["text"] if ok else P.get("danger", "#ff6b6b"))
                else:
                    self._append(item)
        except queue.Empty:
            pass
        if not self._done:
            self.after(100, self._poll)

    def _append(self, text):
        # This compact Tk client is not a full xterm renderer: remove control
        # sequences instead of displaying raw escape bytes as confusing text.
        text = _ANSI_RE.sub("", str(text)).replace("\r\n", "\n").replace("\r", "\n")
        self._out.configure(state="normal")
        self._out.insert("end", text)
        self._out.see("end")
        self._out.configure(state="disabled")

    def _hprev(self, event=None):
        if self._hist and self._hidx > 0:
            self._hidx -= 1
            self._inp.delete(0, "end")
            self._inp.insert(0, self._hist[self._hidx])
        return "break"

    def _hnext(self, event=None):
        if self._hidx < len(self._hist) - 1:
            self._hidx += 1
            self._inp.delete(0, "end")
            self._inp.insert(0, self._hist[self._hidx])
        else:
            self._hidx = len(self._hist)
            self._inp.delete(0, "end")
        return "break"

    def _close(self):
        self._done = True
        self._disconnect()
        self.destroy()
