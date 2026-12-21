"""Declarative plugin UI: the parent renders it, never the plugin process.

A plugin describes widgets as data (labels, entries, buttons). TEN creates the
Tk widgets itself, so plugin code never touches Tk or the app object. Button
clicks go back to the plugin as an ``ui_action`` event with entry values.
"""
from __future__ import annotations

import itertools
import tkinter as tk

from .. import theme

P = theme.PALETTE
_IDS = itertools.count(1)


class PluginPage(tk.Toplevel):
    def __init__(self, master, *, title: str, subtitle: str, widgets: list, on_action=None) -> None:
        super().__init__(master)
        self.page_id = f"page-{next(_IDS)}"
        self.title(title)
        self.configure(bg=P["bg"], padx=18, pady=16)
        self._entries: dict[str, tk.StringVar] = {}
        self._on_action = on_action

        tk.Label(self, text=title, bg=P["bg"], fg=P["text"],
                 font=("Segoe UI", 13, "bold")).pack(anchor="w")
        if subtitle:
            tk.Label(self, text=subtitle, bg=P["bg"], fg=P["muted"],
                     wraplength=460, justify="left").pack(anchor="w", pady=(4, 10))

        for spec in widgets:
            kind = spec.get("type")
            if kind == "label":
                tk.Label(self, text=spec.get("text", ""), bg=P["bg"], fg=P["text"],
                         wraplength=460, justify="left").pack(anchor="w", pady=3)
            elif kind == "entry":
                entry_id = spec.get("id") or f"entry-{len(self._entries)}"
                variable = tk.StringVar(value=spec.get("value", ""))
                self._entries[entry_id] = variable
                tk.Entry(self, textvariable=variable, width=44,
                         bg=P["surface_alt"], fg=P["text"]).pack(anchor="w", pady=3)
            elif kind == "button":
                tk.Button(
                    self, text=spec.get("text", "Run"),
                    command=lambda action=spec.get("action", ""): self._fire(action),
                    bg=P["surface_hi"], fg=P["text"], relief="flat", padx=12, pady=4,
                ).pack(anchor="w", pady=4)
            elif kind == "separator":
                tk.Frame(self, height=1, bg=P["border"]).pack(fill="x", pady=6)

    def _fire(self, action: str) -> None:
        if self._on_action is not None:
            values = {key: variable.get() for key, variable in self._entries.items()}
            self._on_action(action, values)
