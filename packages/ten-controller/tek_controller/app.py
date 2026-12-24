"""Application shell for the TEN Controller.

Changes from the prototype build:
  - Session secret generation (crypto.generate_secret)
  - Descriptor fetching from a live runtime (connect.fetch_descriptor)
  - Native Windows viewer window ("Window VNC") driven by a single-use kickoff
    URL (connect.build_kickoff_url + viewer.ViewerLauncher)
  - Unimplemented stubs replaced with real logic where available
"""
from __future__ import annotations

import platform
import re
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from urllib.parse import urlsplit

from tek_controller import __version__, theme
from tek_controller.connect import (
    ConnectError, build_kickoff_url, control_vm, fetch_control,
    fetch_descriptor, fetch_metrics, fetch_status,
)
from tek_controller.uimarshal import UiMarshaler
from tek_controller.views.info import InfoView
from tek_controller.views.control_panel import ControlPanelView
from tek_controller.views.terminal_window import TerminalWindow
from tek_controller.viewer import ViewerError, ViewerLauncher
from tek_controller.crypto import generate_secret, make_cookie_value, pairing_nonce
from tek_controller.descriptor import (
    DescriptorError,
    SessionDescriptor,
    parse_descriptor,
)
from tek_controller.plugins.manager import PluginManager
from tek_controller.provisioning import Provisioner, max_guest_disk_gb
from tek_controller.session import SessionModel, SessionState
from tek_controller.settings import (
    TIMEOUT_MAX_S,
    TIMEOUT_MIN_S,
    Settings,
    default_settings_path,
    load_settings,
    save_settings,
)
from tek_controller.views.connection import ConnectionView
from tek_controller.views.dashboard import DashboardView
from tek_controller.views.settings import SettingsView
from tek_controller.widgets.primitives import StatusPill
from tek_controller.widgets.sidebar import Sidebar

P = theme.PALETTE

COOKIE_TTL_S = 900  # mirrors runtime/authproxy.py _COOKIE_TTL

VIEW_META: dict[str, tuple[str, str]] = {
    "dashboard": (
        "Session dashboard",
        "Create a temporary environment and watch the runtime link.",
    ),
    "connection": (
        "Connection",
        "Connect to a live runtime or validate a descriptor manually.",
    ),
    "info": (
        "Info",
        "Application, controller, runtime, storage and extension information.",
    ),
    "control_panel": (
        "Control Panel",
        "Live CPU, RAM, disk, and process metrics from the remote runtime host.",
    ),
    "settings": (
        "Settings",
        "Local controller preferences. Nothing here leaves this machine.",
    ),
}


class TekControllerApp:
    def __init__(
        self,
        root: tk.Tk,
        *,
        settings_path: Path | str | None = None,
        create_delay_ms: int = 650,
    ) -> None:
        self.root = root
        # Worker threads must never touch Tk: every cross-thread callback goes
        # through this queue (see tek_controller.uimarshal for the root cause).
        self._ui = UiMarshaler(root)
        theme.init_fonts(root)

        self.settings_path = (
            Path(settings_path) if settings_path is not None else default_settings_path()
        )
        self.settings = load_settings(self.settings_path)
        self.create_delay_ms = create_delay_ms

        self.session = SessionModel()
        self.plugin_manager = PluginManager(self, self.settings_path.parent / "plugins")
        self.descriptor: SessionDescriptor | None = None
        self._live_descriptor_dict: dict | None = None   # from fetch
        self.connection_error_code: str | None = None
        self.current_view = "dashboard"
        self._create_job: str | None = None
        self.viewer = ViewerLauncher()
        self._viewer_poll_job: str | None = None
        self._export_bridge = None
        from tek_controller.apikey_vault import ApiKeyVault

        self.apikey_vault = ApiKeyVault.default(self.settings_path)
        self._rotation_in_progress = False
        self._apikey_poll_job: str | None = None
        self._apikey_check_ms = 15 * 60 * 1000
        self._provision_dialog = None
        self._provision_prompted = False
        # A new awaiting episode (runtime restarted after a guest shutdown)
        # must re-arm the one-shot picker prompt.
        self._was_awaiting = False
        # Set from every fetched descriptor: True when the runtime has no
        # API-key manager (legacy TEN_SESSION_SECRET pairing mode).
        self._runtime_legacy_secret = False

        self._configure_window()
        self._build_header()
        self._build_body()
        self._build_views()

        self.show_view("dashboard")
        self._apply_settings(self.settings)
        self._schedule_apikey_poll()
        self._log_startup()

    # -- window chrome ---------------------------------------------------

    def _configure_window(self) -> None:
        self.root.title("TEN Controller - Temporary Environment for Notebooks")
        self.root.configure(bg=P["bg"])
        self.root.minsize(1120, 720)

        width, height = 1280, 840
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = min(width, max(980, screen_w - 120))
        height = min(height, max(700, screen_h - 140))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 3)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Control-Key-1>", lambda _: self.show_view("dashboard"))
        self.root.bind("<Control-Key-2>", lambda _: self.show_view("connection"))
        self.root.bind("<Control-Key-3>", lambda _: self.show_view("settings"))
        self._set_icon()

    def _set_icon(self) -> None:
        icon = tk.PhotoImage(width=32, height=32)
        icon.put(P["panel"], to=(0, 0, 32, 32))
        for row in range(2):
            for column in range(2):
                x0 = 4 + column * 13
                y0 = 4 + row * 13
                fill = P["text"] if (row, column) == (0, 0) else P["muted"]
                icon.put(fill, to=(x0, y0, x0 + 11, y0 + 11))
        try:
            self.root.iconphoto(True, icon)
        except tk.TclError:
            return
        self._icon = icon

    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=P["panel"], height=60)
        header.pack(fill="x")
        header.pack_propagate(False)

        tk.Frame(header, bg=P["border"], height=1).pack(side="bottom", fill="x")

        brand = tk.Frame(header, bg=P["panel"])
        brand.pack(side="left", padx=(20, 0))

        mark = tk.Canvas(
            brand, width=24, height=24, bg=P["panel"], highlightthickness=0, bd=0
        )
        mark.pack(side="left")
        for row in range(2):
            for column in range(2):
                x0 = column * 13
                y0 = row * 13
                fill = P["text"] if (row, column) == (0, 0) else P["border_strong"]
                mark.create_rectangle(x0, y0, x0 + 11, y0 + 11, fill=fill, outline="")

        wordmark = tk.Frame(brand, bg=P["panel"])
        wordmark.pack(side="left", padx=(10, 0))

        self.brand_label = tk.Label(
            wordmark,
            text="TEN",
            bg=P["panel"],
            fg=P["text"],
            font=theme.fonts().ui_font(14, "bold"),
            anchor="w",
        )
        self.brand_label.pack(anchor="w")
        tk.Label(
            wordmark,
            text="CONTROLLER",
            bg=P["panel"],
            fg=P["dim"],
            font=theme.fonts().mono_font(7, "bold"),
            anchor="w",
        ).pack(anchor="w")

        tk.Frame(header, bg=P["border"], width=1, height=26).pack(side="left", padx=18)
        tk.Label(
            header,
            text="TEMPORARY ENVIRONMENT FOR NOTEBOOKS",
            bg=P["panel"],
            fg=P["muted"],
            font=theme.fonts().mono_font(8),
        ).pack(side="left")

        self.status_pill = StatusPill(header)
        self.status_pill.pack(side="right", padx=(0, 20))
        self.status_pill.set_state(self.session.state)

        self._chip(header, "ten/9").pack(side="right", padx=(0, 8))
        self._chip(header, "V9.1.0").pack(side="right", padx=(0, 8))

    def _chip(self, master: tk.Misc, text: str) -> tk.Frame:
        frame = tk.Frame(
            master,
            bg=P["surface_alt"],
            highlightthickness=1,
            highlightbackground=P["border"],
        )
        tk.Label(
            frame,
            text=text,
            bg=P["surface_alt"],
            fg=P["muted"],
            font=theme.fonts().mono_font(8, "bold"),
            padx=9,
            pady=4,
        ).pack()
        return frame

    def _build_body(self) -> None:
        body = tk.Frame(self.root, bg=P["bg"])
        body.pack(fill="both", expand=True)

        self.sidebar = Sidebar(
            body,
            (
                ("01", "dashboard", "Session"),
                ("02", "connection", "Connection"),
                ("03", "settings", "Settings"),
                ("04", "control_panel", "Control Panel"),
                ("05", "info", "Info"),
            ),
            self.show_view,
        )
        self.sidebar.pack(side="left", fill="y")

        main = tk.Frame(body, bg=P["bg"])
        main.pack(side="left", fill="both", expand=True)

        heading = tk.Frame(main, bg=P["bg"])
        heading.pack(fill="x", padx=28, pady=(18, 12))

        tk.Label(
            heading,
            text="TEN / CONTROLLER",
            bg=P["bg"],
            fg=P["dim"],
            font=theme.fonts().mono_font(8, "bold"),
            anchor="w",
        ).pack(fill="x")

        self.view_title = tk.Label(
            heading,
            text="",
            bg=P["bg"],
            fg=P["text"],
            font=theme.fonts().ui_font(19, "bold"),
            anchor="w",
        )
        self.view_title.pack(fill="x", pady=(4, 2))

        self.view_subtitle = tk.Label(
            heading,
            text="",
            bg=P["bg"],
            fg=P["muted"],
            font=theme.fonts().ui_font(9),
            anchor="w",
            justify="left",
        )
        self.view_subtitle.pack(fill="x")

        self.container = tk.Frame(main, bg=P["bg"])
        self.container.pack(fill="both", expand=True, padx=28, pady=(0, 18))
        self.container.rowconfigure(0, weight=1)
        self.container.columnconfigure(0, weight=1)

    def _build_views(self) -> None:
        self.dashboard = DashboardView(
            self.container,
            on_create=self.create_session,
            on_open_connection=lambda: self.show_view("connection"),
            on_open_vnc=self.open_vnc_window,
            on_open_terminal=self.open_terminal_window,
            on_vm_action=self.vm_action,
            on_snapshots=self.open_snapshots_dialog,
            on_choose_guest=self.open_provision_dialog,
        )
        self.connection_view = ConnectionView(
            self.container,
            on_connect=self.connect,
            on_clear=self.clear_descriptor,
            on_generate_secret=self.generate_secret,
            on_generate_api_key=self.generate_api_key,
            on_fetch=self.fetch_and_connect,
            on_open_display=self.open_display,
        )
        self.settings_view = SettingsView(
            self.container,
            settings_path=self.settings_path,
            on_save=self.save_preferences,
            on_restore=self.restore_default_preferences,
        )

        self.control_panel_view = ControlPanelView(
            self.container, on_refresh=self._fetch_live_metrics,
        )
        self.info_view = InfoView(
            self.container, on_manage_plugins=self.open_plugins_dialog,
        )
        self.views: dict[str, tk.Frame] = {
            "dashboard": self.dashboard,
            "connection": self.connection_view,
            "settings": self.settings_view,
            "control_panel": self.control_panel_view,
            "info": self.info_view,
        }
        for view in self.views.values():
            view.grid(row=0, column=0, sticky="nsew")
            view.grid_remove()

        self.settings_view.load(self.settings)

        # Flat aliases kept for test compatibility
        self.notice_label = self.dashboard.notice_label
        self.session_id_label = self.dashboard.session_id_label.value
        self.event_log = self.dashboard.event_log
        self.connection_status_label = self.connection_view.status_label
        self.descriptor_input = self.connection_view.descriptor_input

    # -- navigation ------------------------------------------------------

    def show_view(self, key: str) -> None:
        view = self.views.get(key)
        if view is None:
            return
        for other in self.views.values():
            other.grid_remove()
        view.grid()
        self.current_view = key
        self.sidebar.set_active(key)
        title, subtitle = VIEW_META[key]
        self.view_title.configure(text=title)
        self.view_subtitle.configure(text=subtitle)
        if key == "connection":
            self.root.after_idle(self.connection_view.host_entry.focus_set)
        elif key == "info":
            self.info_view.set_data(self._info_data())

    # -- secret generation -----------------------------------------------

    def generate_secret(self) -> None:
        # A new secret means a new session: an open viewer would be stale.
        self.viewer.close()
        secret = generate_secret()
        self.connection_view.set_secret(secret)
        nonce = pairing_nonce(secret)
        self.dashboard.log(
            f"New session secret generated. "
            f"Expected pair code: {nonce}. "
            "Copy the secret and set it as TEN_SESSION_SECRET in your provider "
            "environment. If your runtime already printed an API key, use "
            "Connection → Paste Key with that key instead."
        )
        self.dashboard.set_notice(
            f"Secret generated. Pair code: {nonce}\n"
            "Set it as TEN_SESSION_SECRET on the runtime — or Paste Key the "
            "API key the notebook printed — then Fetch."
        )

    # -- API key rotation (Generate API Key + automatic renewal) ----------

    def generate_api_key(self) -> None:
        """Manual rotation, with confirmation and a one-time reveal."""
        from tkinter import messagebox

        if not getattr(self, "_live_secret", None) or not getattr(self, "_live_host", None):
            self.connection_view.set_status(
                "Connect to a runtime first; its API key is rotated in place.",
                code="NOT_CONNECTED", error=True,
            )
            return
        if self._runtime_legacy_secret:
            # Legacy pairing mode: the runtime was started with
            # TEN_SESSION_SECRET and manages no API key — a rotation request
            # can only fail. Explain the fix instead of sending it.
            message = (
                "This runtime was started with TEN_SESSION_SECRET (legacy "
                "session-secret mode), so it manages no API key. Restart the "
                "runtime without that environment variable, reconnect, then "
                "press Generate API Key again."
            )
            self.connection_view.set_status(
                message, code="LEGACY_RUNTIME", error=True,
            )
            self.dashboard.log(
                "Generate API Key skipped: the runtime is in legacy "
                "session-secret mode; API keys need a restart without "
                "TEN_SESSION_SECRET."
            )
            return
        runtime = self._current_runtime_id() or "this runtime"
        if not messagebox.askyesno(
            "Generate API Key",
            f"Generate a new API key for {runtime}?\n\n"
            "The current key stays valid for a short transition, then it is revoked. "
            "Other runtimes are not affected. No VM or disk data is touched.",
            parent=self.root,
        ):
            return
        self._rotate_api_key(automatic=False)

    def _register_api_key(self, secret: bytes, host: str, desc_dict: dict) -> None:
        """Bind the runtime's key metadata and renew it when it is due."""
        from tek_controller.crypto import secret_to_str

        meta = desc_dict.get("api_key") or {}
        runtime_id = meta.get("runtime_id")
        # Remember the pairing mode so Generate API Key can explain it up
        # front instead of attempting a rotation that cannot succeed.
        self._runtime_legacy_secret = not runtime_id
        if not runtime_id:
            return  # legacy TEN_SESSION_SECRET runtime: nothing to manage
        existing = self.apikey_vault.get(runtime_id)
        descriptor_version = int(meta.get("key_version") or 0)
        stored_version = int((existing or {}).get("key_version") or 0)
        if existing and descriptor_version != stored_version:
            # The runtime renewed while we were away. The supplied key is the
            # previous key, not the current one: never overwrite the vault with
            # it. Recover the current key during the bounded grace window.
            self._sync_api_key(secret, host)
            return
        self.apikey_vault.put(
            runtime_id, secret_b64=secret_to_str(secret), host=host,
            created_at=meta.get("created_at"), expires_at=meta.get("expires_at"),
            key_version=meta.get("key_version"), status=meta.get("status"),
        )
        if meta.get("needs_rotation") or self.apikey_vault.needs_rotation(runtime_id):
            self._rotate_api_key(automatic=True)

    def _sync_api_key(self, secret: bytes, host: str) -> None:
        """Recover the current key after a runtime-side renewal."""
        from tek_controller.apikey_client import apikey_sync

        cookie = self._session_cookie_value()
        if not cookie:
            return
        scheme = self._live_scheme()
        self.dashboard.log("The runtime renewed its API key; synchronising the vault…")

        def work() -> None:
            try:
                result = apikey_sync(secret, host, cookie, scheme=scheme)
            except ConnectError as exc:
                self.post(lambda e=exc: self._on_api_key_error(e, True))
                return
            self.post(lambda: self._on_api_key_synced(result, host))

        threading.Thread(target=work, daemon=True).start()

    def _on_api_key_synced(self, result: dict, host: str) -> None:
        from tek_controller.crypto import secret_from_str

        self.apikey_vault.record_rotation(result, host=host)
        self._live_secret = secret_from_str(result["secret"])
        if self._live_descriptor_dict is not None:
            self._live_descriptor_dict["api_key"] = {
                k: v for k, v in result.items() if k != "secret"
            }
        self.dashboard.log(
            f"API key synchronised: runtime {result.get('runtime_id')} is on "
            f"v{result.get('key_version')}."
        )
        if result.get("needs_rotation") or self.apikey_vault.needs_rotation(result["runtime_id"]):
            self._rotate_api_key(automatic=True)

    def _schedule_apikey_poll(self) -> None:
        if self._apikey_poll_job is None:
            self._apikey_poll_job = self.root.after(
                self._apikey_check_ms, self._poll_api_key,
            )

    def _poll_api_key(self) -> None:
        """Low-cost renewal check while connected; no notebook-side scheduler."""
        self._apikey_poll_job = None
        runtime_id = self._current_runtime_id()
        if runtime_id and self.apikey_vault.needs_rotation(runtime_id):
            self._rotate_api_key(automatic=True)
        self._schedule_apikey_poll()

    def _current_runtime_id(self) -> str | None:
        meta = (self._live_descriptor_dict or {}).get("api_key") or {}
        return meta.get("runtime_id")

    def _rotate_api_key(self, *, automatic: bool) -> None:
        from tek_controller.apikey_client import rotate_api_key

        secret = getattr(self, "_live_secret", None)
        host = getattr(self, "_live_host", None)
        cookie = self._session_cookie_value()
        if not secret or not host or not cookie or self._rotation_in_progress:
            return
        self._rotation_in_progress = True
        scheme = self._live_scheme()
        self.dashboard.log(
            "Renewing the API key before expiry…" if automatic
            else "Generating a new API key for this runtime…"
        )

        def work() -> None:
            try:
                result = rotate_api_key(secret, host, cookie, scheme=scheme)
            except ConnectError as exc:
                self.post(lambda e=exc: self._on_api_key_error(e, automatic))
                return
            self.post(lambda: self._on_api_key_rotated(result, host, automatic))

        threading.Thread(target=work, daemon=True).start()

    def _on_api_key_rotated(self, result: dict, host: str, automatic: bool) -> None:
        from tek_controller.crypto import secret_from_str

        self._rotation_in_progress = False
        self.apikey_vault.record_rotation(result, host=host)
        self._live_secret = secret_from_str(result["secret"])
        if self._live_descriptor_dict is not None:
            self._live_descriptor_dict["api_key"] = {
                k: v for k, v in result.items() if k != "secret"
            }
        self.dashboard.log(
            f"API key rotated: runtime {result.get('runtime_id')} is now on "
            f"v{result.get('key_version')}. The old key expires after its grace window."
        )
        if not automatic:
            self._show_api_key_once(result["secret"], result.get("runtime_id", ""))

    def _on_api_key_error(self, exc: ConnectError, automatic: bool) -> None:
        self._rotation_in_progress = False
        self.dashboard.log(f"API key rotation failed: {exc.code}: {exc.message}")
        if not automatic:
            self.connection_view.set_status(
                f"API key rotation failed: {exc.message}", code=exc.code, error=True,
            )

    def _show_api_key_once(self, secret_b64: str, runtime_id: str) -> None:
        """The only place a new API key is displayed. Never logged."""
        window = tk.Toplevel(self.root)
        window.title("New TEN API Key — shown once")
        window.configure(bg=theme.PALETTE["panel"], padx=18, pady=18)
        window.resizable(False, False)
        text = (
            "Copy this key now. It will not be shown again.\n"
            "It is a secret: do not share it or publish output containing it.\n"
            f"Runtime: {runtime_id}"
        )
        tk.Label(
            window, text=text, justify="left", bg=theme.PALETTE["panel"],
            fg=theme.PALETTE["text"], font=theme.fonts().ui_font(9),
        ).pack(anchor="w")
        entry = tk.Entry(window, width=52, font=theme.fonts().mono_font(9))
        entry.insert(0, secret_b64)
        entry.config(state="readonly")
        entry.pack(fill="x", pady=12)

        def copy() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(secret_b64)

        tk.Button(window, text="Copy", command=copy).pack(side="left", padx=(0, 8))
        tk.Button(window, text="Close", command=window.destroy).pack(side="left")
        window.transient(self.root)
        window.grab_set()

    # -- descriptor fetch ------------------------------------------------

    def fetch_and_connect(self) -> None:
        secret = self.connection_view.get_secret()
        host = self.connection_view.get_host()

        if not secret and host:
            # Reconnect with the stored key for this runtime, never a new one.
            recovered = self.apikey_vault.secret_for_host(host)
            if recovered:
                runtime_id, secret = recovered
                self.dashboard.log(f"Using the stored API key for runtime {runtime_id}.")

        if not secret:
            self.connection_view.set_status(
                "Paste the API key printed by the notebook (Paste Key), "
                "or generate a session secret first.",
                code="NO_SECRET", error=True,
            )
            return
        if not host or host == "abc-def-123.trycloudflare.com":
            self.connection_view.set_status(
                "Enter the tunnel hostname printed by the notebook.",
                code="NO_HOST",
                error=True,
            )
            return

        # Advance state machine: IDLE→PREPARING→CONNECTING or PREPARING→CONNECTING
        if self.session.state is SessionState.IDLE:
            self.session.transition(SessionState.PREPARING, "fetch requested")
        if self.session.state is SessionState.PREPARING:
            self.session.transition(SessionState.CONNECTING, "fetching descriptor")
        elif self.session.state is SessionState.FAILED:
            self.session.transition(SessionState.IDLE, "retry after failure")
            self.session.transition(SessionState.PREPARING, "fetch requested")
            self.session.transition(SessionState.CONNECTING, "fetching descriptor")
        self._sync_status()
        self.connection_view.set_status(
            "CONNECTING → Reaching tunnel host…", code="CONNECTING_TO_TUNNEL"
        )
        self.dashboard.log(f"Fetching descriptor from {host}…")

        def _fetch() -> None:
            # Phase 1: connecting to tunnel
            def _phase(msg: str, code: str) -> None:
                self.post(lambda m=msg, c=code:
                    self.connection_view.set_status(m, code=c))

            _phase("AUTHENTICATING → Requesting descriptor…", "AUTHENTICATING")
            try:
                desc_dict = fetch_descriptor(
                    secret, host,
                    verify_expiry=self.settings.verify_expiry,
                    timeout_s=self.settings.connect_timeout_s,
                    scheme=self._scheme_for_host(host),
                )
            except ConnectError as exc:
                # BUG A FIX: Python 3 deletes `exc` when the except block
                # exits, so a plain `lambda: cb(exc)` raises NameError.
                # Capture it in the default argument before the block exits.
                _exc = exc
                self.post(lambda e=_exc: self._on_fetch_error(e))
                return
            except Exception as exc:  # noqa: BLE001 - never leave the UI stuck on "AUTHENTICATING"
                _exc = ConnectError(
                    "INTERNAL_ERROR",
                    f"Unexpected {type(exc).__name__} while fetching the descriptor: {exc}",
                )
                self.post(lambda e=_exc: self._on_fetch_error(e))
                return
            self.post(lambda: self._on_fetch_ok(secret, host, desc_dict))

        threading.Thread(target=_fetch, daemon=True).start()

    def _on_fetch_error(self, exc: ConnectError) -> None:
        is_retry = exc.code in ("NOT_READY", "TIMEOUT")
        msg = exc.message
        if is_retry:
            msg += " — click Fetch & Connect to retry."
        self.connection_view.set_status(msg, code=exc.code, error=not is_retry)
        self.connection_view.set_open_display_enabled(False)
        self.dashboard.log(f"Fetch: {exc.code}")
        # Losing the network does NOT prove the remote VM was destroyed.
        if self.session.state in (
            SessionState.RUNNING, SessionState.DISCONNECTED, SessionState.STOPPED,
        ):
            if self.session.state is not SessionState.DISCONNECTED:
                self.session.transition(SessionState.DISCONNECTED, exc.message)
            self.session.failure_code = exc.code
            self.session.failure_reason = exc.message
            self.dashboard.set_runtime_status("DISCONNECTED")
        elif self.session.state not in (SessionState.IDLE, SessionState.FAILED):
            self.session.fail(exc.code, exc.message)
        self._sync_status()

    def _on_fetch_ok(self, secret: bytes, host: str, desc_dict: dict) -> None:
        import json
        raw = json.dumps(desc_dict, indent=2)

        try:
            parsed = parse_descriptor(
                raw, check_expiry=self.settings.verify_expiry
            )
        except DescriptorError as exc:
            self._reject_descriptor(exc)
            return

        if self.viewer.is_running() and self.viewer.host != host:
            self.viewer.close()
            self.dashboard.log("Closed the viewer window for the previous host.")
        self._live_descriptor_dict = desc_dict
        self._live_secret = secret
        self._live_host = host
        self._live_session_id = parsed.session_id
        self.descriptor = parsed
        self._register_api_key(secret, host, desc_dict)

        width, height = parsed.display.geometry
        disp_host = urlsplit(parsed.display.url).hostname or host
        self.connection_view.set_descriptor_text(raw)
        self.connection_view.set_fields(
            session_id=parsed.session_id,
            runtime=parsed.runtime_version,
            host=f"{disp_host} / {width}x{height}",
            guest=f"{parsed.guest.os} / {parsed.guest.state}",
        )
        awaiting = parsed.guest.state == "awaiting_config"
        self.connection_view.set_status(
            "The runtime is waiting for you to choose a guest OS."
            if awaiting else
            "Descriptor fetched and verified. Click Open Display to connect.",
            code="AWAITING_GUEST" if awaiting else "READY",
        )
        # No QEMU exists yet while the runtime awaits a guest configuration.
        self.connection_view.set_open_display_enabled(not awaiting)
        self.dashboard.set_environment(parsed.environment, parsed.resources)
        self.dashboard.set_runtime(parsed.runtime_version)
        self.dashboard.set_runtime_status(
            "AWAITING GUEST CONFIG" if awaiting
            else f"READY / GUEST {parsed.guest.state.upper()}"
        )
        self.dashboard.set_vm_actions_enabled(not awaiting)
        self.dashboard.set_choose_guest_enabled(awaiting)

        self.session_id_label.configure(text=parsed.session_id)
        self.dashboard.log(
            f"Descriptor fetched: {parsed.protocol}, "
            f"session {parsed.session_id}, guest {parsed.guest.os}."
        )
        self.dashboard.set_notice(
            f"Connected to {host}.\nSession: {parsed.session_id}"
        )
        try: self.control_panel_view.start_polling()
        except Exception: pass
        if awaiting:
            self.dashboard.set_notice(
                "The runtime is ready but no VM is running.\n"
                "Choose a guest OS to boot it."
            )
            self.dashboard.log("Runtime awaits a guest configuration (/tek/provision).")
            if self._needs_provision_prompt(
                was_awaiting=self._was_awaiting, awaiting=True
            ):
                self._provision_prompted = True
                self.open_provision_dialog()
        # Advance from CONNECTING → RUNNING only once a real guest exists.
        elif self.session.state is SessionState.CONNECTING:
            self.session.bind_session(parsed.session_id)
            self.session.transition(SessionState.RUNNING, "descriptor verified")
        self._was_awaiting = awaiting
        self._sync_status()
        self.dashboard.display.set_state(self.session.state)

    # -- guest provisioning (await_guest runtimes) ------------------------

    def _gpu_advertisement(self) -> tuple[list[str], list[str]]:
        """GPU modes/notes the runtime says it can really offer."""
        environment = self.descriptor.environment if self.descriptor else None
        if environment is None:
            return [], []
        gpu = environment.details.get("security_profile", {}).get("gpu", {})
        return list(gpu.get("available_modes", [])), list(gpu.get("notes", []))

    def _provision_dialog_alive(self) -> bool:
        """True while the guest-picker window still exists on screen."""
        if self._provision_dialog is None:
            return False
        try:
            return bool(self._provision_dialog.winfo_exists())
        except tk.TclError:
            return False

    def _needs_provision_prompt(self, *, was_awaiting: bool, awaiting: bool) -> bool:
        """Whether this fetched descriptor should (re)open the guest picker.

        One-shot per awaiting episode (a picker the user is filling in
        must not be yanked around on every fetch), but a picker the user
        CLOSED must come back on the next Fetch & Connect while the
        runtime still awaits a guest configuration. Reported bug: close
        the dialog → Fetch & Connect → it never reopens.
        """
        if not awaiting:
            return False
        prompted = self._provision_prompted
        if not was_awaiting:
            # New awaiting episode (e.g. the runtime was restarted after
            # a guest shutdown): re-arm the one-shot prompt.
            prompted = False
        return not prompted or not self._provision_dialog_alive()

    def open_provision_dialog(self) -> None:
        from tek_controller.views.provision_dialog import ProvisionDialog

        if self._provision_dialog is not None:
            try:
                exists = self._provision_dialog.winfo_exists()
            except tk.TclError:
                exists = False
            if exists:
                # Guests saved while this dialog was open must show up on the
                # next open without restarting the Controller.
                try:
                    self._provision_dialog.refresh_catalog()
                except Exception:
                    pass
                self._provision_dialog.lift()
                return
        modes, notes = self._gpu_advertisement()
        limit = max_guest_disk_gb(
            self.descriptor.environment if self.descriptor else None
        )
        self._provision_dialog = ProvisionDialog(
            self, available_gpu_modes=modes, gpu_notes=notes,
            max_disk_gb=limit,
        )

    def open_plugins_dialog(self) -> None:
        from tek_controller.views.plugins_dialog import PluginsDialog

        existing = getattr(self, "_plugins_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        self._plugins_dialog = PluginsDialog(self)

    def open_snapshots_dialog(self) -> None:
        secret = getattr(self, "_live_secret", None)
        host = getattr(self, "_live_host", None)
        if not secret or not host or self.descriptor is None:
            self.dashboard.log("Connect to a runtime before managing disk snapshots.")
            return
        from tek_controller.views.snapshots_dialog import SnapshotsDialog

        existing = getattr(self, "_snapshots_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        self._snapshots_dialog = SnapshotsDialog(self)

    def start_guest_provisioning(self, entry, *, on_progress, on_done, on_error, qcow2=None) -> None:
        """Send the signed guest config in a worker thread, then poll until boot.

        With ``qcow2`` the local disk is uploaded first (resumable, SHA-256
        verified) and the payload references the server-issued disk id instead
        of an ISO. A Windows path is never sent to the runtime.
        """
        secret = getattr(self, "_live_secret", None)
        host = getattr(self, "_live_host", None)
        if not secret or not host or self.descriptor is None:
            on_error(ConnectError("NOT_READY", "Fetch a descriptor before provisioning."))
            return
        provisioner = Provisioner(
            secret, host,
            session_id=self.descriptor.session_id,
            scheme=self._live_scheme(),
        )
        try:
            payload = entry.to_payload()
        except Exception as exc:  # noqa: BLE001 - shown verbatim in the dialog
            on_error(ConnectError("INVALID_GUEST", str(exc)))
            return
        self.dashboard.log(f"Provisioning guest: {entry.name}")

        def _work() -> None:
            try:
                if qcow2 is not None:
                    from tek_controller.qcow2_upload import upload_disk

                    def _cookie() -> str:
                        return make_cookie_value(
                            secret, self.descriptor.session_id,
                            int(time.time()) + COOKIE_TTL_S,
                        )

                    def _upload_progress(done: int, total: int) -> None:
                        text = (
                            f"Uploading QCOW2… {done / 1024**3:.1f}/"
                            f"{total / 1024**3:.1f} GB"
                        )
                        self.post(on_progress, text)

                    disk_id = upload_disk(
                        secret, host, _cookie, qcow2.path,
                        scheme=self._live_scheme(), progress=_upload_progress,
                    )
                    for key in ("alpine", "iso_url", "sha256"):
                        payload.pop(key, None)
                    payload["disk_id"] = disk_id
                    payload["disk_gb"] = 0
                status = provisioner.run(
                    payload,
                    on_progress=lambda text: self.post(on_progress, text),
                )
            except ConnectError as exc:
                _exc = exc   # Python deletes `exc` after the except block
                self.post(lambda e=_exc: on_error(e))
                return
            except Exception as exc:  # noqa: BLE001 - never strand the dialog
                _exc = ConnectError(
                    "INTERNAL_ERROR",
                    f"Unexpected {type(exc).__name__} while provisioning: {exc}",
                )
                self.post(lambda e=_exc: on_error(e))
                return
            self.post(lambda: on_done(status))
            # Refresh the descriptor: guest.state becomes booting/ready, which
            # unlocks Open Display through the normal fetch path.
            self.post(self._on_guest_booted)

        threading.Thread(target=_work, daemon=True).start()

    def _on_guest_booted(self) -> None:
        self.dashboard.log("Guest configuration accepted; the VM is starting.")
        self.fetch_and_connect()

    # -- display ---------------------------------------------------------

    @staticmethod
    def _scheme_for_host(host: str) -> str:
        return "http" if host.split(":", 1)[0] in ("127.0.0.1", "localhost", "::1") else "https"

    def _live_scheme(self) -> str:
        if self.descriptor is not None:
            return urlsplit(self.descriptor.display.url).scheme or "https"
        return self._scheme_for_host(getattr(self, "_live_host", ""))

    def _display_target(self) -> tuple[str, str]:
        host = getattr(self, "_live_host", "")
        if self.descriptor is not None:
            parts = urlsplit(self.descriptor.display.url)
            return parts.netloc or host, parts.scheme or "https"
        return host, self._scheme_for_host(host)

    def open_display(self) -> None:
        secret = getattr(self, "_live_secret", None)
        host = getattr(self, "_live_host", None)
        if not secret or not host:
            self.connection_view.set_status(
                "Fetch a descriptor first.", code="NOT_READY", error=True
            )
            return
        display_host, scheme = self._display_target()
        from tek_core.platform import default_platform

        capabilities = default_platform().viewer_capabilities()
        if not capabilities["available"]:
            self.connection_view.set_status(
                f"Native guest display is unavailable: {capabilities['reason']}",
                code="VIEWER_UNSUPPORTED", error=True,
            )
            self.dashboard.log(
                f"Native viewer unavailable: {capabilities['reason']} "
                "No browser-tab fallback is used."
            )
            return
        if self.viewer.is_running():
            self.connection_view.set_status(
                "The viewer window is already open.", code="VIEWER_OPEN"
            )
            self.dashboard.log("Viewer window is already open.")
            return
        try:
            # A fresh single-use URL per window: reopening always works.
            self.viewer.launch(
                build_kickoff_url(secret, display_host, scheme=scheme),
                host=display_host,
                export_bridge=self._ensure_export_bridge(),
            )
        except ViewerError as exc:
            self.connection_view.set_status(str(exc), code="VIEWER_ERROR", error=True)
            self.dashboard.log(f"Viewer could not start: {exc}")
            return
        self.connection_view.set_status(
            "Viewer window open. Closing it does not stop the VM.", code="VIEWER_OPEN"
        )
        self.dashboard.log(f"Native viewer window opened for {host}.")
        self._schedule_viewer_poll()

    # -- export the guest disk from the display window --------------------

    def _ensure_export_bridge(self) -> dict:
        """Start (once) the loopback bridge the viewer window calls."""
        if self._export_bridge is None:
            from tek_controller.export_bridge import ExportBridge

            self._export_bridge = ExportBridge(self._export_disk_to_library)
            self._export_bridge.start()
        return self._export_bridge.start()

    def _export_disk_to_library(self, progress):
        """Runner for the bridge: Export Disk, then download into the library."""
        from tek_controller.disk_export_flow import export_and_download
        from tek_controller.export_bridge import open_folder

        secret = getattr(self, "_live_secret", None)
        host = getattr(self, "_live_host", None)
        cookie = self._session_cookie_value()
        if not secret or not host or not cookie:
            raise ConnectError(
                "NOT_CONNECTED", "Reconnect the runtime before exporting the disk."
            )

        def report(message, percent) -> None:
            progress(message, percent)
            self.post(lambda m=message: self.dashboard.log(m))

        info = export_and_download(
            secret, host, cookie, scheme=self._live_scheme(), progress=report,
        )
        folder = info.path.parent
        self.post(
            lambda: self.dashboard.log(
                f"Saved {info.path.name} to {folder}. Opening the folder…"
            ),
        )
        open_folder(folder)
        return folder

    def _schedule_viewer_poll(self) -> None:
        if self._viewer_poll_job is None:
            self._viewer_poll_job = self.root.after(400, self._poll_viewer)

    def _poll_viewer(self) -> None:
        self._viewer_poll_job = None
        exited = self.viewer.poll()
        if exited is not None:
            self.dashboard.log(f"Viewer window closed (exit {exited.returncode}).")
            if exited.returncode and exited.log_tail:
                # The tail may contain a navigation URL; never print credentials.
                line = re.sub(r"https?://\S+", "<url>", exited.log_tail.splitlines()[-1])
                self.dashboard.log(f"Viewer: {line[:200]}")
            if self.descriptor is not None:
                self.connection_view.set_status(
                    "Viewer closed. Click Open Display to reconnect.", code="READY"
                )
            return
        if self.viewer.is_running():
            self._schedule_viewer_poll()

    # -- Info view ---------------------------------------------------------

    def _info_data(self) -> dict[str, dict[str, object]]:
        """Real, current values for the Info view; unknowns stay Not Available."""
        from tek_controller.qcow2 import storage_dir

        descriptor = self.descriptor
        environment = descriptor.environment if descriptor else None
        features = dict(environment.features) if environment else {}
        details = dict(environment.details) if environment else {}
        virtualization = details.get("virtualization", {})
        qemu = details.get("qemu", {})
        library = storage_dir()
        disks = list(library.glob("*.qcow2"))
        usage = sum(path.stat().st_size for path in disks)
        if features.get("kvm") == "available":
            acceleration = "KVM"
        elif features.get("tcg") == "available":
            acceleration = "TCG"
        else:
            acceleration = "Not Available"
        return {
            "Application": {
                "Name": "TEN — Temporary Environment for Notebooks",
                "Version": __version__,
                "Build": f"{__version__} (V9 Final development)",
                "Status": "Running",
            },
            "Controller": {
                "Version": __version__,
                "Operating System": f"{platform.system()} {platform.release()}",
                "Architecture": platform.machine(),
                "Status": "Running",
            },
            "Runtime": {
                "Version": descriptor.runtime_version if descriptor else "Not connected",
                "Status": self.session.state.value,
                "Provider": environment.display_name if environment else "Not Available",
                "Provider Capabilities": (
                    ", ".join(f"{key}={value}" for key, value in features.items())
                    or "Not Available"
                ),
            },
            "Virtualization": {
                "QEMU Version": qemu.get("version", "Not Available"),
                "Backend": virtualization.get("mode", "Not Available"),
                "Acceleration": acceleration,
                "VM Architectures": "x86_64",
            },
            "Storage": {
                "QCOW2 Library": str(library),
                "ISO Library": "Runtime-managed (remote cache)",
                "Library Usage": f"{usage / 1024**2:.1f} MB in {len(disks)} disk(s)",
            },
            "Extensions": self._plugin_info(),
            "About": {
                "Project": "TEN — provider-independent temporary virtual machines",
                "License": "MIT",
                "Documentation": "docs/ in the source tree",
                "Repository": "Local source tree (not published)",
            },
        }

    def _plugin_info(self) -> dict[str, object]:
        manager = getattr(self, "plugin_manager", None)
        if manager is None:
            return {
                "Installed Plugins": "0",
                "Enabled Plugins": "0",
                "Plugin System": "Not available in this build",
            }
        return manager.info()

    # -- live metrics -------------------------------------------------------

    def _session_cookie_value(self) -> str:
        """Mint a fresh ``tek_session`` cookie for the live session.

        The cookie is stateless and the runtime only hands one to a browser,
        so the controller derives its own. Minting per call keeps the 15-minute
        TTL from silently expiring the control panel and the terminal.
        """
        secret = getattr(self, "_live_secret", None)
        session_id = getattr(self, "_live_session_id", "")
        if not secret or not session_id:
            return ""
        return make_cookie_value(
            secret, session_id, int(time.time()) + COOKIE_TTL_S
        )

    def _fetch_live_metrics(self) -> dict | None:
        host   = getattr(self,'_live_host',None)
        cookie = self._session_cookie_value()
        if not host or not cookie: return None
        try:
            return fetch_metrics(
                self.secret, host, cookie,
                timeout_s=self.settings.connect_timeout_s,
                scheme=self._live_scheme(),
            )
        except Exception: return None

    # -- VNC / Terminal windows -------------------------------------------

    def open_vnc_window(self) -> None:
        """Dashboard 'Open VNC' button — the same native viewer window."""
        self.open_display()

    def open_terminal_window(self) -> None:
        host   = getattr(self,'_live_host',None)
        cookie = self._session_cookie_value()
        if not host:
            self.dashboard.log('No active session — connect first.')
            return
        if not cookie:
            self.dashboard.log('Fetch & Connect first to get a session cookie.')
            return
        TerminalWindow(self.root, tunnel_host=host, session_cookie=cookie).focus_set()
        self.dashboard.log(f'Terminal window opened for {host}.')

    # -- VM operations ----------------------------------------------------

    def vm_action(self, action: str) -> None:
        if action not in ("reset", "shutdown", "export"):
            raise ValueError(f"Unsupported VM action: {action}")
        secret = getattr(self, "_live_secret", None)
        host = getattr(self, "_live_host", None)
        cookie = self._session_cookie_value()
        if not secret or not host or not cookie:
            self.dashboard.log("No connected runtime — fetch a descriptor first.")
            return
        scheme = self._live_scheme()
        self.dashboard.set_vm_actions_enabled(False)
        self.dashboard.set_operation_status(f"{action.upper()} REQUESTED")
        self.dashboard.log(f"VM {action} requested.")

        def _work() -> None:
            try:
                control_vm(
                    secret, host, cookie, action,
                    timeout_s=self.settings.connect_timeout_s, scheme=scheme,
                )
                deadline = time.monotonic() + 300
                while True:
                    result = fetch_control(
                        secret, host, cookie,
                        timeout_s=self.settings.connect_timeout_s, scheme=scheme,
                    )
                    state = result.get("status")
                    if state in ("completed", "failed"):
                        self.post(
                            lambda r=result: self._on_vm_action_result(action, r)
                        )
                        return
                    if time.monotonic() >= deadline:
                        raise ConnectError(
                            "TIMEOUT", f"VM {action} did not finish within 300 s."
                        )
                    time.sleep(0.5)
            except ConnectError as exc:
                _exc = exc
                self.post(
                    lambda e=_exc: self._on_vm_action_error(
                        action, e.code, e.message
                    )
                )
            except Exception as exc:  # noqa: BLE001 - never leave controls stuck
                _exc = exc
                self.post(
                    lambda e=_exc: self._on_vm_action_error(
                        action, "INTERNAL_ERROR", f"{type(e).__name__}: {e}"
                    ),
                    e=_exc,
                )

        threading.Thread(target=_work, daemon=True).start()

    def _on_vm_action_result(self, action: str, result: dict) -> None:
        self.dashboard.set_vm_actions_enabled(True)
        details = result.get("details") or {}
        if result.get("status") == "failed":
            self._on_vm_action_error(
                action,
                str(details.get("code", "OPERATION_FAILED")),
                str(details.get("message", "The runtime operation failed.")),
            )
            return
        self.dashboard.set_operation_status(f"{action.upper()} COMPLETED")
        self.dashboard.log(f"VM {action} completed.")
        if action == "shutdown":
            self.viewer.close()
            self.connection_view.set_open_display_enabled(False)
            if self.session.state in (SessionState.RUNNING, SessionState.DISCONNECTED):
                self.session.transition(SessionState.STOPPING, "shutdown completed")
            if self.session.state is SessionState.STOPPING:
                self.session.transition(SessionState.STOPPED, "VM stopped")
            self.dashboard.set_runtime_status("VM STOPPED")
            self.dashboard.set_operation_status("SHUTDOWN COMPLETED — VM STOPPED")
            self.dashboard.set_notice(
                "The guest VM is stopped. The runtime connection is preserved for disk export."
            )
            self._sync_status()
        elif action == "reset":
            self.dashboard.set_runtime_status("VM RESET COMPLETED")
        elif action == "export":
            path = details.get("path")
            self.dashboard.set_notice(
                f"Disk exported on the runtime: {path or 'export complete'}. "
                "Use Or use QCOW2 file → Download from runtime… to save it locally."
            )
            self.dashboard.log(
                f"Disk export ready: {path or 'path not returned'} "
                "(download it into the local library from the QCOW2 dialog)."
            )

    def _on_vm_action_error(self, action: str, code: str, message: str) -> None:
        self.dashboard.set_vm_actions_enabled(True)
        self.dashboard.set_operation_status(f"{action.upper()} FAILED — {code}", error=True)
        self.dashboard.log(f"VM {action} failed: {code}: {message}")

    # -- session actions (dashboard) ------------------------------------

    def create_session(self) -> None:
        if self.session.state is SessionState.FAILED:
            self.session.transition(SessionState.IDLE, "reset after failure")
        if self.session.state is not SessionState.IDLE:
            self.dashboard.set_notice("A session is already in progress.")
            return

        self.session.transition(SessionState.PREPARING, "create session requested")
        self._reset_connection_view()
        self.dashboard.set_session_id("-")
        self.dashboard.set_state(self.session.state)
        self.dashboard.set_runtime("REQUESTED")
        self.dashboard.set_runtime_status("PREPARING")
        self.dashboard.set_notice(
            "Go to Connection → Generate Secret → copy to your provider → run the runtime."
        )
        self.dashboard.log("Create session: switching to Connection view.")
        self._sync_status()

        self.root.after(self.create_delay_ms, lambda: self.show_view("connection"))

    # -- manual paste connect -------------------------------------------

    def connect(self) -> bool:
        raw = self.connection_view.get_descriptor_text()
        try:
            parsed = parse_descriptor(raw, check_expiry=self.settings.verify_expiry)
        except DescriptorError as error:
            self._reject_descriptor(error)
            return False

        self.connection_error_code = None
        self.descriptor = parsed
        host = urlsplit(parsed.display.url).hostname or "-"
        width, height = parsed.display.geometry
        self.connection_view.set_fields(
            session_id=parsed.session_id,
            runtime=parsed.runtime_version,
            host=f"{host} / {width}x{height}",
            guest=f"{parsed.guest.os} / {parsed.guest.state}",
        )
        self.connection_view.set_status("Descriptor valid.", code="VALID")
        self.session_id_label.configure(text=parsed.session_id)
        self.dashboard.log(
            f"Descriptor validated: {parsed.protocol}, session {parsed.session_id}."
        )
        return True

    def _reject_descriptor(self, error: DescriptorError) -> None:
        self.connection_error_code = error.code
        self.descriptor = None
        self.connection_view.clear_fields()
        self.connection_view.set_status(error.message, code=error.code, error=True)
        self.dashboard.log(f"Descriptor rejected: {error.code}.")

    def set_descriptor_text(self, text: str) -> None:
        self.connection_view.set_descriptor_text(text)

    def clear_descriptor(self) -> None:
        self._reset_connection_view()
        self.dashboard.log("Descriptor cleared.")

    def _reset_connection_view(self) -> None:
        self.connection_view.set_descriptor_text("")
        self.connection_view.clear_fields()
        self.connection_view.set_status("No descriptor loaded.")
        self.connection_view.set_open_display_enabled(False)
        self.connection_error_code = None
        self.descriptor = None
        self._live_descriptor_dict = None

    # -- preferences ----------------------------------------------------

    def _settings_from_form(self) -> Settings | None:
        timeout = self.settings_view.timeout_value()
        if timeout is None:
            self.settings_view.set_status(
                f"Timeout must be {TIMEOUT_MIN_S}–{TIMEOUT_MAX_S} s.", error=True
            )
            return None
        return Settings(
            fit_display=bool(self.settings_view.fit_var.get()),
            scale_percent=int(self.settings_view.scale_var.get()),
            show_grid=bool(self.settings_view.grid_var.get()),
            connect_timeout_s=timeout,
            verify_expiry=bool(self.settings_view.verify_var.get()),
            remembered_host=self.settings.remembered_host,
        )

    def save_preferences(self) -> bool:
        updated = self._settings_from_form()
        if updated is None:
            return False
        try:
            save_settings(updated, self.settings_path)
        except OSError:
            self.settings_view.set_status("Settings file not writable.", error=True)
            return False
        self.settings = updated
        self._apply_settings(updated)
        self.settings_view.set_status("Preferences saved.")
        self.dashboard.log("Preferences saved.")
        return True

    def restore_default_preferences(self) -> None:
        self.settings_view.load(Settings())
        self.settings_view.set_status("Defaults restored. Save to apply.")

    def _apply_settings(self, settings: Settings) -> None:
        self.dashboard.display.set_grid_visible(settings.show_grid)
        self.dashboard.display.set_scale(settings.scale_percent)
        self.dashboard.display.set_fit(settings.fit_display)

    # -- misc -----------------------------------------------------------

    def _sync_status(self) -> None:
        self.status_pill.set_state(self.session.state)
        self.dashboard.set_state(self.session.state)

    @property
    def secret(self) -> bytes | None:
        return getattr(self,"_live_secret",None)

    def _log_startup(self) -> None:
        self.dashboard.log("Controller started.")
        self.dashboard.log(
            "Go to Connection, generate a secret, and fetch from a live runtime."
        )

    def post(self, callback, /, *args, **kwargs) -> None:
        """Run ``callback`` on the Tk main thread. Safe from any thread.

        Worker threads must use this instead of ``root.after()``: Tk raises
        ``RuntimeError: main thread is not in main loop`` for cross-thread
        calls made while ``mainloop()`` is not running (the CI warning fixed
        by tek_controller.uimarshal).
        """
        self._ui.post(callback, *args, **kwargs)

    def close(self) -> None:
        if self._create_job is not None:
            self.root.after_cancel(self._create_job)
        if self._viewer_poll_job is not None:
            self.root.after_cancel(self._viewer_poll_job)
            self._viewer_poll_job = None
        if self._apikey_poll_job is not None:
            self.root.after_cancel(self._apikey_poll_job)
            self._apikey_poll_job = None
        # Closing the controller closes the viewer window too. The guest VM is
        # owned by the runtime and is deliberately left alone.
        self.viewer.close()
        if self._export_bridge is not None:
            self._export_bridge.stop()
            self._export_bridge = None
        self.plugin_manager.close()
        # Stop the UI marshaler before destroying the interpreter; worker
        # threads posting after this point are dropped, never raised.
        self._ui.close()
        self.root.destroy()
