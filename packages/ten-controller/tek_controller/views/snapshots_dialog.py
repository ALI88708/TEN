"""Disk snapshot manager: create, list, restore, delete, commit, verify.

The runtime enforces a stopped VM; this dialog only surfaces its verdicts.
Every entry is a DISK snapshot — RAM and device state are not saved, and the
UI says so instead of implying a full VM checkpoint.
"""
from __future__ import annotations

import threading
import time
import tkinter as tk

from .. import theme
from ..connect import ConnectError
from ..crypto import make_cookie_value
from ..snapshots import snapshot_action

P = theme.PALETTE
COOKIE_TTL_S = 900


class SnapshotsDialog(tk.Toplevel):
    def __init__(self, app) -> None:
        super().__init__(app.root)
        self.app = app
        self.title("Disk snapshots — TEN")
        self.configure(bg=P["bg"], padx=18, pady=16)
        self.resizable(False, False)
        self._busy = False
        self._status = tk.StringVar(value="Loading snapshots…")
        self._snapshot_name = tk.StringVar()
        self._description = tk.StringVar()
        self._build()
        self._refresh()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        tk.Label(
            self, text="Disk snapshots", bg=P["bg"], fg=P["text"],
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")
        tk.Label(
            self,
            text="Overlays on the VM's QCOW2. Disk state only — RAM and device "
                 "state are NOT saved. The VM must be stopped for changes.",
            bg=P["bg"], fg=P["muted"], wraplength=560, justify="left",
        ).pack(anchor="w", pady=(4, 10))

        self._listbox = tk.Listbox(
            self, height=7, width=86, bg=P["surface_alt"], fg=P["text"],
            selectbackground=P["surface_hi"], relief="flat",
            highlightthickness=1, highlightbackground=P["border"],
            font=theme.fonts().mono_font(8),
        )
        self._listbox.pack(fill="both", expand=True)

        form = tk.Frame(self, bg=P["bg"])
        form.pack(fill="x", pady=(10, 0))
        tk.Label(form, text="Name", bg=P["bg"], fg=P["muted"]).grid(row=0, column=0, sticky="w")
        tk.Entry(form, textvariable=self._snapshot_name, width=26, bg=P["surface_alt"], fg=P["text"]).grid(row=0, column=1, padx=8)
        tk.Label(form, text="Description", bg=P["bg"], fg=P["muted"]).grid(row=0, column=2, sticky="w")
        tk.Entry(form, textvariable=self._description, width=30, bg=P["surface_alt"], fg=P["text"]).grid(row=0, column=3, padx=8)

        buttons = tk.Frame(self, bg=P["bg"])
        buttons.pack(fill="x", pady=(10, 0))
        for text, command in (
            ("Create", self._create),
            ("Restore", self._restore),
            ("Restore base", self._restore_base),
            ("Delete", self._delete),
            ("Commit", self._commit),
            ("Verify", self._verify),
            ("Refresh", self._refresh),
            ("Close", self.destroy),
        ):
            tk.Button(
                buttons, text=text, command=command,
                bg=P["surface_hi"], fg=P["text"], relief="flat", padx=8, pady=4,
            ).pack(side="left", padx=(0, 6))

        tk.Label(
            self, textvariable=self._status, bg=P["bg"], fg=P["muted"],
            wraplength=560, justify="left",
        ).pack(anchor="w", pady=(10, 0))

    # ------------------------------------------------------------------ #
    def _cookie(self) -> str:
        return make_cookie_value(
            self.app._live_secret, self.app.descriptor.session_id,
            int(time.time()) + COOKIE_TTL_S,
        )

    def _call(self, action: str, **fields) -> None:
        if self._busy:
            return
        self._busy = True
        secret = self.app._live_secret
        host = self.app._live_host

        def work() -> None:
            try:
                result = snapshot_action(
                    secret, host, self._cookie, action,
                    scheme=self.app._live_scheme(), **fields,
                )
            except ConnectError as exc:
                _exc = exc
                self.app.root.after(0, lambda e=_exc: self._failed(e))
                return
            except Exception as exc:  # noqa: BLE001 - never strand the dialog
                _exc = ConnectError("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")
                self.app.root.after(0, lambda e=_exc: self._failed(e))
                return
            self.app.root.after(0, lambda: self._succeeded(action, result))

        threading.Thread(target=work, daemon=True).start()

    def _succeeded(self, action: str, result: dict) -> None:
        self._busy = False
        if action == "list":
            self._render(result)
            return
        self._status.set(f"{action} completed: {result.get('name', result)}")
        self._refresh()

    def _failed(self, exc) -> None:
        self._busy = False
        self._status.set(f"{exc.code}: {exc.message}")

    def _render(self, listing: dict) -> None:
        self._listbox.delete(0, "end")
        self._entries = listing["snapshots"]
        for entry in self._entries:
            marker = " [active]" if entry["name"] == listing["active"] else ""
            self._listbox.insert(
                "end",
                f"{entry['name']}{marker} | {entry['created_at'][:19]} | "
                f"{entry['file_size_bytes'] / 1024**2:.1f} MB | {entry['description']}",
            )
        if not self._entries:
            self._listbox.insert("end", "No snapshots yet. Stop the VM and press Create.")
        self._status.set(f"Active boot disk: {listing['active']} (disk state only).")

    # ------------------------------------------------------------------ #
    def _selected(self) -> str | None:
        selection = self._listbox.curselection()
        if not selection or not self._entries:
            return None
        index = selection[0]
        return self._entries[index]["name"] if index < len(self._entries) else None

    def _create(self) -> None:
        name = self._snapshot_name.get().strip()
        if not name:
            self._status.set("Give the snapshot a name first (letters, digits, - or _).")
            return
        self._call("create", name=name, description=self._description.get().strip())

    def _restore(self) -> None:
        name = self._selected()
        if name:
            self._call("restore", name=name)
        else:
            self._status.set("Select a snapshot to restore.")

    def _restore_base(self) -> None:
        self._call("restore", name="base")

    def _delete(self) -> None:
        name = self._selected()
        if name:
            self._call("delete", name=name)
        else:
            self._status.set("Select a snapshot to delete.")

    def _commit(self) -> None:
        name = self._selected()
        if name:
            self._call("commit", name=name)
        else:
            self._status.set("Select a snapshot to commit into the base disk.")

    def _verify(self) -> None:
        name = self._selected()
        if name:
            self._call("verify", name=name)
        else:
            self._status.set("Select a snapshot to verify.")

    def _refresh(self) -> None:
        self._entries = []
        self._call("list")
