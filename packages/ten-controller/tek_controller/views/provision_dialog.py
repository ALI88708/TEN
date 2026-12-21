"""Guest-OS picker shown when the runtime reports ``awaiting_config``.

The user picks a saved guest (or adds a new one: name + direct ISO URL +
optional SHA-256), presses Boot, and this dialog sends ONE signed provisioning
request through the app. Only x86_64 bootable ISOs are supported; macOS is not
offered. GPU choices are limited to what the runtime says it can actually do.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import theme
from ..gpu_modes import GPU_MODE_HELP, GPU_MODE_LABELS, TUNING_PRESETS
from ..guests import (
    GuestEntry,
    GuestEntryError,
    delete_custom,
    load_catalog,
    load_custom,
    upsert_custom,
)

P = theme.PALETTE


class ProvisionDialog(tk.Toplevel):
    def __init__(
        self, app, *, available_gpu_modes=(), gpu_notes=(), max_disk_gb=None,
    ) -> None:
        super().__init__(app.root)
        self.app = app
        self.title("Choose the guest OS — TEN")
        self.configure(bg=P["bg"], padx=18, pady=16)
        self.resizable(False, False)
        self._available_gpu = list(available_gpu_modes) or ["off"]
        self._gpu_notes = list(gpu_notes)
        self._max_disk_gb = max_disk_gb
        self._qcow2 = None  # selected local QCOW2 (boot source instead of an ISO)
        self._busy = False

        self._guest_name = tk.StringVar()
        self._url = tk.StringVar()
        self._sha = tk.StringVar()
        default_disk = 20.0 if max_disk_gb is None else min(20.0, max_disk_gb)
        self._disk = tk.StringVar(value=f"{default_disk:g}")
        self._ram = tk.StringVar()
        self._vcpu = tk.StringVar()
        self._firmware = tk.StringVar(value="bios")
        self._machine = tk.StringVar(value="pc")
        self._gpu = tk.StringVar(value="auto")
        # The combobox shows "mode — help"; the mode itself stays in _gpu.
        self._gpu_display = tk.StringVar(value="auto")
        self._tuning = tk.StringVar(value="balanced")
        self._tpm = tk.BooleanVar(value=False)
        self._secure = tk.BooleanVar(value=False)
        self._status = tk.StringVar(
            value="The runtime is waiting. Pick an OS and press Boot."
        )

        self._build()
        self._reload_catalog()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ #

    def _build(self) -> None:
        tk.Label(
            self, text="Choose the operating system to boot",
            bg=P["bg"], fg=P["text"], font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")
        tk.Label(
            self,
            text="No VM is running yet. Your choice is sent once, signed with the "
                 "session secret.\nx86_64 bootable ISO images only; macOS is not supported.",
            bg=P["bg"], fg=P["muted"], justify="left",
        ).pack(anchor="w", pady=(4, 12))

        picker = tk.Frame(self, bg=P["bg"])
        picker.pack(fill="x", pady=(0, 10))
        tk.Label(picker, text="Saved guests:", bg=P["bg"], fg=P["muted"]).pack(side="left")
        self._guest_var = tk.StringVar()
        self._guest_menu = ttk.Combobox(
            picker, textvariable=self._guest_var, state="readonly", width=42,
        )
        self._guest_menu.pack(side="left", padx=8)
        self._guest_menu.bind("<<ComboboxSelected>>", self._on_pick)
        tk.Button(
            picker, text="Save", command=self._save, bg=P["surface_hi"], fg=P["text"],
            relief="flat", padx=10,
        ).pack(side="left", padx=(0, 4))
        tk.Button(
            picker, text="Delete", command=self._delete, bg=P["surface_hi"], fg=P["text"],
            relief="flat", padx=10,
        ).pack(side="left")

        form = tk.Frame(self, bg=P["surface"], padx=12, pady=12)
        form.pack(fill="x")
        self._field(form, 0, "Name", self._guest_name, "Alpine Linux")
        self._field(form, 1, "ISO URL (https)", self._url, "https://…/os.iso")
        self._field(form, 2, "SHA-256 (optional)", self._sha, "64 hex chars")
        disk_label = "Disk GB"
        if self._max_disk_gb is not None:
            disk_label = f"Disk GB (host max {self._max_disk_gb:g})"
        self._field(form, 3, disk_label, self._disk, "20")
        self._field(form, 4, "RAM MB (blank = auto)", self._ram, "auto")
        self._field(form, 5, "vCPU (blank = auto)", self._vcpu, "auto")

        qcow2_row = tk.Frame(form, bg=P["surface"])
        qcow2_row.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        tk.Button(
            qcow2_row, text="Or use QCOW2 file", command=self._open_qcow2,
            bg=P["surface_hi"], fg=P["text"], relief="flat", padx=10,
        ).pack(side="left")
        self._qcow2_label = tk.Label(
            qcow2_row, text="", bg=P["surface"], fg=P["muted"],
            font=theme.fonts().ui_font(8),
        )
        self._qcow2_label.pack(side="left", padx=10)

        choices = tk.Frame(form, bg=P["surface"])
        choices.grid(row=7, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self._choice(choices, "Firmware", self._firmware, ("bios", "uefi"))
        self._choice(choices, "Machine", self._machine, ("pc", "q35"))
        self._choice(choices, "Tuning", self._tuning, TUNING_PRESETS)

        gpu_row = tk.Frame(form, bg=P["surface"])
        gpu_row.grid(row=8, column=0, columnspan=2, sticky="w", pady=(6, 0))
        tk.Label(gpu_row, text="GPU:", bg=P["surface"], fg=P["muted"]).pack(side="left")
        modes = ["auto"] + [m for m in self._available_gpu if m != "off"] + ["off"]
        self._gpu_menu = ttk.Combobox(
            gpu_row, textvariable=self._gpu_display, state="readonly", width=72,
            values=[f"{m} — {GPU_MODE_LABELS[m]}" for m in modes],
        )
        self._gpu_menu.current(0)
        self._gpu_menu.pack(side="left", padx=8)
        self._gpu_menu.bind("<<ComboboxSelected>>", self._on_gpu_label)

        flags = tk.Frame(form, bg=P["surface"])
        flags.grid(row=9, column=0, columnspan=2, sticky="w", pady=(6, 0))
        tk.Checkbutton(
            flags, text="TPM 2.0", variable=self._tpm, bg=P["surface"],
            fg=P["text"], selectcolor=P["surface_hi"], activebackground=P["surface"],
        ).pack(side="left")
        tk.Checkbutton(
            flags, text="Secure Boot (UEFI)", variable=self._secure, bg=P["surface"],
            fg=P["text"], selectcolor=P["surface_hi"], activebackground=P["surface"],
        ).pack(side="left", padx=12)

        tk.Label(
            self, text=GPU_MODE_HELP, bg=P["bg"], fg=P["dim"],
            wraplength=560, justify="left",
        ).pack(anchor="w", pady=(10, 0))
        if self._gpu_notes:
            tk.Label(
                self, text="\n".join(self._gpu_notes), bg=P["bg"], fg=P["muted"],
                wraplength=560, justify="left",
            ).pack(anchor="w", pady=(6, 0))

        tk.Label(
            self, textvariable=self._status, bg=P["bg"], fg=P["muted"],
            wraplength=560, justify="left",
        ).pack(anchor="w", pady=(12, 8))

        buttons = tk.Frame(self, bg=P["bg"])
        buttons.pack(fill="x")
        self._boot_button = tk.Button(
            buttons, text="Boot", command=self._boot, bg=P["text"], fg=P["inverse"],
            relief="flat", padx=26, pady=6, font=("Segoe UI", 10, "bold"),
        )
        self._boot_button.pack(side="left")
        tk.Button(
            buttons, text="Close", command=self._on_close, bg=P["surface_hi"],
            fg=P["text"], relief="flat", padx=16, pady=6,
        ).pack(side="left", padx=10)

    def _field(self, parent, row, label, variable, placeholder) -> None:
        tk.Label(parent, text=label, bg=P["surface"], fg=P["muted"]).grid(
            row=row, column=0, sticky="w", pady=3,
        )
        entry = tk.Entry(
            parent, textvariable=variable, width=56, bg=P["surface_alt"],
            fg=P["text"], insertbackground=P["text"], relief="flat",
        )
        entry.grid(row=row, column=1, sticky="w", padx=(10, 0), pady=3)

    def _choice(self, parent, label, variable, values) -> None:
        tk.Label(parent, text=label, bg=P["surface"], fg=P["muted"]).pack(side="left", padx=(0, 4))
        ttk.Combobox(
            parent, textvariable=variable, values=list(values), state="readonly", width=10,
        ).pack(side="left", padx=(0, 14))

    # ------------------------------------------------------------------ #

    def _reload_catalog(self) -> None:
        self._entries = load_catalog()
        names = [e.name for e in self._entries]
        self._guest_menu.configure(values=names)
        if names:
            self._guest_menu.current(0)
            self._on_pick()

    def refresh_catalog(self) -> None:
        """Re-read the catalog when an existing dialog is shown again.

        Guests saved since this dialog was constructed must appear without
        restarting the Controller; an unchanged list keeps the user's current
        form selection untouched.
        """
        entries = load_catalog()
        names = [e.name for e in entries]
        if names == [e.name for e in self._entries]:
            return
        self._entries = entries
        self._guest_menu.configure(values=names)
        if names and self._guest_var.get() not in names:
            self._guest_menu.current(0)
            self._on_pick()

    def _open_qcow2(self) -> None:
        from .qcow2_dialog import Qcow2Dialog

        Qcow2Dialog(self.app, on_select=self._on_qcow2)

    def _on_qcow2(self, info) -> None:
        """A validated local QCOW2 replaces the ISO as the boot source."""
        self._qcow2 = info
        self._url.set("")
        self._sha.set("")
        self._guest_name.set(info.path.stem)
        self._qcow2_label.configure(
            text=f"{info.path.name} ({info.virtual_size_gb:.1f} GB virtual)"
        )
        self._status.set(
            "QCOW2 selected. It will be uploaded to the runtime (verified by "
            "SHA-256), then booted without an ISO."
        )

    def _on_pick(self, *_args) -> None:
        entry = next((e for e in self._entries if e.name == self._guest_var.get()), None)
        if entry is None:
            return
        self._qcow2 = None
        self._qcow2_label.configure(text="")
        self._guest_name.set("" if entry.alpine else entry.name)
        self._url.set(entry.iso_url)
        self._sha.set(entry.sha256)
        self._disk.set(str(entry.disk_gb or 20))
        self._ram.set("" if entry.ram_mb is None else str(entry.ram_mb))
        self._vcpu.set("" if entry.vcpu is None else str(entry.vcpu))
        self._firmware.set(entry.firmware)
        self._machine.set(entry.machine)
        self._tuning.set(entry.tuning)
        self._tpm.set(entry.tpm)
        self._secure.set(entry.secure_boot)
        self._gpu.set(entry.gpu)
        self._set_gpu_label(entry.gpu)

    def _set_gpu_label(self, mode: str) -> None:
        label = f"{mode} — {GPU_MODE_LABELS[mode]}"
        values = list(self._gpu_menu.cget("values"))
        if label not in values:
            values.append(label)
            self._gpu_menu.configure(values=values)
        self._gpu.set(mode)
        self._gpu_display.set(label)

    def _on_gpu_label(self, *_args) -> None:
        self._gpu.set(self._gpu_display.get().split(" — ", 1)[0])

    def _collect(self, *, disk_only: bool = False) -> GuestEntry:
        name = self._guest_name.get().strip()
        iso_url = "" if disk_only else self._url.get().strip()
        entry = GuestEntry(
            name=name or self._guest_var.get() or "Guest OS",
            iso_url=iso_url,
            alpine=disk_only or not iso_url,
            sha256="" if disk_only else self._sha.get().strip(),
            disk_gb=0.0 if disk_only else float(self._disk.get().strip() or 0),
            ram_mb=int(self._ram.get()) if self._ram.get().strip() else None,
            vcpu=int(self._vcpu.get()) if self._vcpu.get().strip() else None,
            firmware=self._firmware.get(),
            machine=self._machine.get(),
            gpu=self._gpu.get(),
            tuning=self._tuning.get(),
            tpm=bool(self._tpm.get()),
            secure_boot=bool(self._secure.get()),
        )
        entry.validate()
        return entry

    def _save(self) -> None:
        try:
            entry = self._collect()
        except (GuestEntryError, ValueError) as exc:
            self._status.set(str(exc))
            return
        upsert_custom(entry)
        self._reload_catalog()
        self._guest_var.set(entry.name)
        self._status.set(f"Saved “{entry.name}” to your local guest catalog.")

    def _delete(self) -> None:
        name = self._guest_var.get()
        if name not in [e.name for e in load_custom()]:
            self._status.set("Only your own saved guests can be deleted.")
            return
        delete_custom(name)
        self._reload_catalog()
        self._status.set(f"Deleted “{name}”.")

    def _boot(self) -> None:
        if self._busy:
            return
        disk_only = self._qcow2 is not None
        try:
            entry = self._collect(disk_only=disk_only)
        except (GuestEntryError, ValueError) as exc:
            self._status.set(str(exc))
            return
        if not disk_only and self._max_disk_gb is not None and entry.disk_gb > self._max_disk_gb:
            self._status.set(
                f"Disk {entry.disk_gb:g} GB does not fit: this host allows at most "
                f"{self._max_disk_gb:g} GB for the guest disk (space is kept for "
                "the ISO and the host). Lower Disk GB and press Boot again."
            )
            return
        self._busy = True
        self._boot_button.configure(state="disabled")
        self._status.set("Uploading QCOW2…" if disk_only else "Provisioning…")
        self.app.start_guest_provisioning(
            entry,
            on_progress=self._on_progress,
            on_done=self._on_done,
            on_error=self._on_error,
            qcow2=self._qcow2,
        )

    def _on_progress(self, text: str) -> None:
        self._status.set(text)

    def _on_done(self, _status: dict) -> None:
        self._status.set("Guest is starting. Opening the display is now available.")
        self._busy = False
        self._boot_button.configure(state="normal")
        self.destroy()

    def _on_error(self, exc) -> None:
        self._busy = False
        self._boot_button.configure(state="normal")
        self._status.set(f"{exc.code}: {exc.message}")

    def _on_close(self) -> None:
        # Closing the dialog never cancels the remote boot; it only hides the UI.
        self.destroy()
