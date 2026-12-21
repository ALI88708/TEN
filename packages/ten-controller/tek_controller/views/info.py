"""Info view: application, controller, runtime, virtualization, storage, about.

Every value comes from the app (live descriptor, real local library, platform).
Unknown values are shown as "Not Available", never invented.

The seven cards overflow small windows, so the body lives on a canvas with a
vertical scrollbar and mouse-wheel scrolling (the tab previously had none).
"""
from __future__ import annotations

import tkinter as tk

from tek_controller import theme
from tek_controller.widgets.primitives import ActionButton, Card, KeyValueRow, SectionHeader

P = theme.PALETTE

SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Application", ("Name", "Version", "Build", "Status")),
    ("Controller", ("Version", "Operating System", "Architecture", "Status")),
    ("Runtime", ("Version", "Status", "Provider", "Provider Capabilities")),
    ("Virtualization", ("QEMU Version", "Backend", "Acceleration", "VM Architectures")),
    ("Storage", ("QCOW2 Library", "ISO Library", "Library Usage")),
    ("Extensions", ("Installed Plugins", "Enabled Plugins", "Plugin System")),
    ("About", ("Project", "License", "Documentation", "Repository")),
)


class InfoView(tk.Frame):
    def __init__(self, master: tk.Misc, *, on_manage_plugins=None) -> None:
        super().__init__(master, bg=P["bg"])
        self._on_manage_plugins = on_manage_plugins
        self._rows: dict[tuple[str, str], KeyValueRow] = {}

        self._canvas = tk.Canvas(self, bg=P["bg"], highlightthickness=0, bd=0)
        scrollbar = tk.Scrollbar(self, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)

        container = tk.Frame(self._canvas, bg=P["bg"])
        self._window_id = self._canvas.create_window((0, 0), window=container, anchor="nw")
        container.columnconfigure(0, weight=1)
        container.columnconfigure(1, weight=1)
        container.bind(
            "<Configure>",
            lambda _e: self._canvas.configure(scrollregion=self._canvas.bbox("all")),
        )
        # Cards follow the viewport width when the window is resized.
        self._canvas.bind(
            "<Configure>",
            lambda e: self._canvas.itemconfigure(
                self._window_id, width=max(e.width, self._canvas.winfo_width())
            ),
        )

        def _on_wheel(event) -> None:
            # Only react when the pointer is inside this view.
            if not str(getattr(event, "widget", "")).startswith(str(self)):
                return
            delta = getattr(event, "delta", 0)
            if delta:
                steps = delta // 120 or (1 if delta > 0 else -1)
                self._canvas.yview_scroll(-steps, "units")
            elif getattr(event, "num", None) == 4:
                self._canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                self._canvas.yview_scroll(1, "units")

        # Windows/macOS report <MouseWheel> deltas; X11 uses buttons 4/5.
        self.bind_all("<MouseWheel>", _on_wheel, add="+")
        self.bind_all("<Button-4>", _on_wheel, add="+")
        self.bind_all("<Button-5>", _on_wheel, add="+")

        for index, (section, labels) in enumerate(SECTIONS):
            card = Card(container, padding=16)
            card.grid(
                row=index // 2, column=index % 2, sticky="nsew",
                padx=(0, 12) if index % 2 == 0 else (0, 0), pady=(0, 12),
            )
            SectionHeader(card.body, f"{index + 1:02d}", section).pack(fill="x")
            for label in labels:
                row = KeyValueRow(card.body, label.upper(), "Not Available")
                row.pack(fill="x", pady=2)
                self._rows[(section, label)] = row
            if section == "Extensions":
                ActionButton(
                    card.body, "Manage Plugins",
                    lambda: self._on_manage_plugins and self._on_manage_plugins(),
                    variant="secondary",
                ).pack(fill="x", pady=(8, 0))

    def set_data(self, data: dict[str, dict[str, object]]) -> None:
        for (section, label), row in self._rows.items():
            value = data.get(section, {}).get(label)
            row.set(str(value) if value not in (None, "") else "Not Available")
        # Row text can wrap and change heights; keep the scroll region honest.
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def value(self, section: str, label: str) -> str:
        return self._rows[(section, label)].value.cget("text")
