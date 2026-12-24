"""QCOW2 picker: local library, Windows Explorer browse, validation, import.

This dialog only chooses and validates a **local** disk. It never implies the
runtime can read a Windows path; the selected file is uploaded over the signed
channel when the user boots (see app.start_guest_provisioning).

It can also pull an exported disk *back* from the runtime, so a guest's disk is
not trapped on temporary provider storage.
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import filedialog

from .. import theme
from ..connect import ConnectError
from ..qcow2 import Qcow2Error, import_file, inspect_file, list_library, storage_dir
from ..qcow2_export import _default_transport, download_export, list_exports

P = theme.PALETTE


def _ui_call(widget, fn) -> None:
    """Queue `fn` onto the main thread from a worker thread.

    Workers must never call widget.after() directly: _tkinter raises
    `RuntimeError: main thread is not in main loop` for cross-thread calls
    made while mainloop() is not running. The app's UiMarshaler owns the
    queue; callbacks posted after close are dropped, never raised.
    """
    app = getattr(widget, "app", None)
    if app is not None:
        app.post(fn)
        return
    if threading.current_thread() is threading.main_thread():
        try:
            widget.after(0, fn)
        except tk.TclError:
            pass  # the window is gone


class Qcow2Dialog(tk.Toplevel):
    def __init__(self, app, *, on_select) -> None:
        super().__init__(app.root)
        self.app = app
        self._on_select = on_select
        self._items = []
        self._external = None
        self.title("Use a QCOW2 disk — TEN")
        self.configure(bg=P["bg"], padx=18, pady=16)
        self.resizable(False, False)
        self._status = tk.StringVar(value="Choose a disk from your library, or browse for one.")
        self._build()
        self._refresh()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        tk.Label(
            self, text="Boot from a QCOW2 disk", bg=P["bg"], fg=P["text"],
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")
        self._location = tk.Label(
            self, text="", bg=P["bg"], fg=P["dim"], justify="left",
            wraplength=560, font=theme.fonts().ui_font(8),
        )
        self._location.pack(anchor="w", pady=(4, 10))

        self._listbox = tk.Listbox(
            self, height=7, width=78, bg=P["surface_alt"], fg=P["text"],
            selectbackground=P["surface_hi"], relief="flat",
            highlightthickness=1, highlightbackground=P["border"],
            font=theme.fonts().mono_font(9),
        )
        self._listbox.pack(fill="both", expand=True)
        self._listbox.bind("<<ListboxSelect>>", self._on_pick)

        tk.Label(
            self, textvariable=self._status, bg=P["bg"], fg=P["muted"],
            wraplength=560, justify="left",
        ).pack(anchor="w", pady=(10, 8))

        buttons = tk.Frame(self, bg=P["bg"])
        buttons.pack(fill="x")
        for text, command, primary in (
            ("Use selected", self._use_selected, True),
            ("Download from runtime…", self._download_from_runtime, False),
            ("Browse…", self._browse, False),
            ("Import to library", self._import_external, False),
            ("Refresh", self._refresh, False),
            ("Close", self.destroy, False),
        ):
            tk.Button(
                buttons, text=text, command=command,
                bg=P["text"] if primary else P["surface_hi"],
                fg=P["inverse"] if primary else P["text"],
                relief="flat", padx=12, pady=5,
            ).pack(side="left", padx=(0, 8))

    # ------------------------------------------------------------------ #
    def _refresh(self) -> None:
        library = storage_dir()
        self._location.configure(text=f"Library: {library}")
        self._items = list_library()
        self._listbox.delete(0, "end")
        for info in self._items:
            self._listbox.insert(
                "end",
                f"{info.path.name}  |  {info.virtual_size_gb:.1f} GB virtual"
                f"  |  {info.file_size_mb:.1f} MB file  |  qcow v{info.version}",
            )
        if not self._items:
            self._status.set(
                "Your QCOW2 library is empty. Use Browse… to pick a disk; it will "
                "be validated before anything is uploaded."
            )

    def _on_pick(self, *_args) -> None:
        info = self._selected_info()
        if info is not None:
            self._external = None
            self._status.set(self._describe(info))

    def _selected_info(self):
        selection = self._listbox.curselection()
        if not selection:
            return None
        index = selection[0]
        return self._items[index] if index < len(self._items) else None

    @staticmethod
    def _describe(info) -> str:
        text = (
            f"{info.path.name}: {info.virtual_size_gb:.1f} GB virtual disk, "
            f"{info.file_size_mb:.1f} MB on disk, QCOW v{info.version} "
            f"(verified by {info.method})."
        )
        if info.warnings:
            text += "\n" + "\n".join(info.warnings)
        return text

    # ------------------------------------------------------------------ #
    def _browse(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="Choose a QCOW2 disk",
            filetypes=[("QCOW2 disks", "*.qcow2"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            info = inspect_file(path)
        except Qcow2Error as exc:
            self._external = None
            self._status.set(f"{exc.code}: {exc.message}")
            return
        self._external = info
        self._status.set(self._describe(info))

    def _import_external(self) -> None:
        if self._external is None:
            self._status.set("Browse… and choose a valid QCOW2 file first.")
            return
        try:
            imported = import_file(self._external.path)
        except Qcow2Error as exc:
            self._status.set(f"{exc.code}: {exc.message}")
            return
        self._external = None
        self._refresh()
        self._status.set(f"Imported {imported.path.name} into your QCOW2 library.")

    def _use_selected(self) -> None:
        info = self._external or self._selected_info()
        if info is None:
            self._status.set("Select a disk from the list, or Browse… for one.")
            return
        self._on_select(info)
        self.destroy()

    # ------------------------------------------------------------------ #
    # Download an export back from the runtime
    # ------------------------------------------------------------------ #

    def _transport(self):
        """Signed transport for the live runtime, or None without a session."""
        secret = getattr(self.app, "_live_secret", None)
        host = getattr(self.app, "_live_host", None)
        cookie = self.app._session_cookie_value() if hasattr(
            self.app, "_session_cookie_value") else ""
        if not secret or not host or not cookie:
            return None
        scheme = self.app._live_scheme() if hasattr(self.app, "_live_scheme") else "https"
        timeout = getattr(self.app.settings, "connect_timeout_s", 15)
        return _default_transport(secret, host, cookie, scheme, timeout)

    def _download_from_runtime(self) -> None:
        transport = self._transport()
        if transport is None:
            self._status.set(
                "Connect to a runtime and fetch its descriptor before downloading a disk."
            )
            return
        self._status.set("Listing exported disks on the runtime…")

        def work() -> None:
            try:
                exports = list_exports(transport)
            except ConnectError as exc:
                _ui_call(self, lambda: self._status.set(f"{exc.code}: {exc.message}"))
                return
            _ui_call(self, lambda: self._offer(exports))

        threading.Thread(target=work, daemon=True).start()

    def _offer(self, exports) -> None:
        if not exports:
            self._status.set(
                "No exported disks on the runtime. Shut the VM down and press "
                "Export Disk first — export needs a stopped VM."
            )
            return
        picker = getattr(self, "_picker", None)
        if picker is not None and picker.winfo_exists():
            picker.focus_set()
            return
        self._picker = ExportPickerDialog(self, exports)


class ExportPickerDialog(tk.Toplevel):
    """Pick one exported disk on the runtime and stream it into the library."""

    def __init__(self, owner: Qcow2Dialog, exports: list[dict]) -> None:
        super().__init__(owner)
        self.owner = owner
        self.app = owner.app
        self._exports = list(exports)
        self._busy = False
        self.title("Download an exported disk — TEN")
        self.configure(bg=P["bg"], padx=18, pady=16)
        self.resizable(False, False)
        self.transient(owner)
        self._status = tk.StringVar(
            value="Only exported disks can be downloaded; they are complete files "
                  "on the runtime, never a partial upload."
        )
        self._build()

    def _build(self) -> None:
        tk.Label(
            self, text="Exported QCOW2 disks on the runtime", bg=P["bg"], fg=P["text"],
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        self._listbox = tk.Listbox(
            self, height=7, width=70, bg=P["surface_alt"], fg=P["text"],
            selectbackground=P["surface_hi"], relief="flat",
            highlightthickness=1, highlightbackground=P["border"],
            font=theme.fonts().mono_font(9),
        )
        self._listbox.pack(fill="both", expand=True, pady=(8, 8))
        tk.Label(
            self, textvariable=self._status, bg=P["bg"], fg=P["muted"],
            wraplength=560, justify="left",
        ).pack(anchor="w", pady=(0, 8))
        buttons = tk.Frame(self, bg=P["bg"])
        buttons.pack(fill="x")
        for text, command, primary in (
            ("Download", self._download, True),
            ("Delete from runtime", self._delete, False),
            ("Refresh", self._refresh, False),
            ("Close", self.destroy, False),
        ):
            tk.Button(
                buttons, text=text, command=command,
                bg=P["text"] if primary else P["surface_hi"],
                fg=P["inverse"] if primary else P["text"],
                relief="flat", padx=12, pady=5,
            ).pack(side="left", padx=(0, 8))
        self._render()

    def _render(self) -> None:
        self._listbox.delete(0, "end")
        for item in self._exports:
            size_gb = item.get("size_bytes", 0) / 1024**3
            self._listbox.insert("end", f"{item['export_id']}  |  {size_gb:.2f} GB")
        if self._exports:
            self._listbox.selection_set(0)

    def _selected(self) -> str | None:
        selection = self._listbox.curselection()
        if not selection:
            return None
        return self._exports[selection[0]]["export_id"]

    def _refresh(self) -> None:
        if self._busy:
            return
        transport = self.owner._transport()
        if transport is None:
            self._status.set("The runtime session is no longer connected.")
            return
        self._status.set("Refreshing…")

        def work() -> None:
            try:
                exports = list_exports(transport)
            except ConnectError as exc:
                _ui_call(self, lambda: self._status.set(f"{exc.code}: {exc.message}"))
                return
            _ui_call(self, lambda: self._set_exports(exports))

        threading.Thread(target=work, daemon=True).start()

    def _set_exports(self, exports) -> None:
        self._exports = list(exports)
        self._render()
        self._status.set("No exported disks found on the runtime." if not exports
                         else "Choose a disk and press Download.")

    def _download(self) -> None:
        export_id = self._selected()
        if export_id is None:
            self._status.set("Select an export first.")
            return
        if self._busy:
            return
        transport = self.owner._transport()
        if transport is None:
            self._status.set("The runtime session is no longer connected.")
            return
        self._busy = True
        self._status.set(f"Downloading {export_id}…")

        def progress(offset: int, total: int) -> None:
            percent = 100.0 * offset / total if total else 100.0
            _ui_call(
                self,
                lambda: self._status.set(
                    f"Downloading {export_id}: {offset / 1024**2:.1f} MB / "
                    f"{total / 1024**2:.1f} MB ({percent:.0f}%)"
                ),
            )

        def work() -> None:
            try:
                info = download_export(
                    transport, export_id, library=storage_dir(), progress=progress,
                )
            except (ConnectError, Qcow2Error) as exc:
                _ui_call(self, lambda: self._failed(f"{exc.code}: {exc.message}"))
                return
            _ui_call(self, lambda: self._finished(info))

        threading.Thread(target=work, daemon=True).start()

    def _failed(self, message: str) -> None:
        self._busy = False
        self._status.set(message)

    def _finished(self, info) -> None:
        self._busy = False
        self._status.set(f"Saved {info.path.name} to your QCOW2 library.")
        self.owner._refresh()
        self.owner._status.set(f"Downloaded {info.path.name} into your QCOW2 library.")

    def _delete(self) -> None:
        export_id = self._selected()
        if export_id is None:
            self._status.set("Select an export first.")
            return
        if self._busy:
            return
        self._busy = True
        self._status.set(f"Deleting {export_id} from the runtime…")
        transport = self.owner._transport()
        if transport is None:
            self._busy = False
            self._status.set("The runtime session is no longer connected.")
            return

        def work() -> None:
            try:
                transport({"action": "delete", "export_id": export_id})
            except ConnectError as exc:
                _ui_call(self, lambda: self._failed(f"{exc.code}: {exc.message}"))
                return
            _ui_call(self, lambda: self._deleted(export_id))

        threading.Thread(target=work, daemon=True).start()

    def _deleted(self, export_id: str) -> None:
        self._busy = False
        self._exports = [item for item in self._exports if item["export_id"] != export_id]
        self._render()
        self._status.set(f"Deleted {export_id} from the runtime.")
