"""Plugin manager UI: install, grant, enable, disable, update, uninstall.

No fake store: everything shown here comes from the local plugin directory.
Operations are local (manifest/filesystem/process), so they run synchronously;
any failure is shown with its real code instead of being swallowed.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog

from .. import theme
from ..plugins.manifest import ManifestError
from ..plugins.manager import PluginError
from ..plugins.permissions import KNOWN_PERMISSIONS
from ..plugins.policy import PolicyError

P = theme.PALETTE


class PluginsDialog(tk.Toplevel):
    def __init__(self, app) -> None:
        super().__init__(app.root)
        self.app = app
        self.manager = app.plugin_manager
        self.title("Plugins — TEN")
        self.configure(bg=P["bg"], padx=18, pady=16)
        self.resizable(False, False)
        self._status = tk.StringVar(
            value="Plugins run in a separate process and only get the permissions you grant."
        )
        self._build()
        self._refresh()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        tk.Label(self, text="Plugin manager", bg=P["bg"], fg=P["text"],
                 font=("Segoe UI", 13, "bold")).pack(anchor="w")
        self._listbox = tk.Listbox(
            self, height=8, width=86, bg=P["surface_alt"], fg=P["text"],
            selectbackground=P["surface_hi"], relief="flat",
            highlightthickness=1, highlightbackground=P["border"],
            font=theme.fonts().mono_font(8),
        )
        self._listbox.pack(fill="both", expand=True, pady=(10, 0))

        buttons = tk.Frame(self, bg=P["bg"])
        buttons.pack(fill="x", pady=(10, 0))
        for text, command in (
            ("Install…", self._install),
            ("Update…", self._update),
            ("Enable", self._enable),
            ("Disable", self._disable),
            ("Permissions…", self._permissions),
            ("Uninstall", self._uninstall),
            ("Refresh", self._refresh),
            ("Close", self.destroy),
        ):
            tk.Button(buttons, text=text, command=command,
                      bg=P["surface_hi"], fg=P["text"], relief="flat",
                      padx=8, pady=4).pack(side="left", padx=(0, 6))

        tk.Label(self, textvariable=self._status, bg=P["bg"], fg=P["muted"],
                 wraplength=560, justify="left").pack(anchor="w", pady=(10, 0))

    # ------------------------------------------------------------------ #
    def _refresh(self) -> None:
        # Rebuilding the list must not silently drop the user's selection,
        # otherwise the next Enable/Disable acts on nothing.
        selected = self._selected() if hasattr(self, "_plugins") else None
        selected_id = selected["id"] if selected else None
        self._plugins = self.manager.discover()
        self._listbox.delete(0, "end")
        for plugin in self._plugins:
            if not plugin["valid"]:
                self._listbox.insert("end", f"{plugin['id']} | INVALID: {plugin['error']}")
                continue
            manifest = plugin["manifest"]
            state = "enabled" if plugin["enabled"] else "disabled"
            granted = ", ".join(plugin["granted"]) or "none"
            self._listbox.insert(
                "end",
                f"{manifest.id} v{manifest.version} | {state} | grants: {granted} | "
                f"{manifest.description}",
            )
        if not self._plugins:
            self._listbox.insert("end", "No plugins installed. Use Install… to add one.")
        if selected_id is not None:
            for index, plugin in enumerate(self._plugins):
                if plugin["id"] == selected_id:
                    self._listbox.selection_set(index)
                    break

    def _selected(self):
        selection = self._listbox.curselection()
        if not selection:
            return None
        index = selection[0]
        return self._plugins[index] if index < len(self._plugins) else None

    def _guard(self, action) -> None:
        try:
            message = action()
        except (PluginError, ManifestError, PolicyError) as exc:
            self._status.set(f"{exc.code}: {exc.message}")
        except Exception as exc:  # noqa: BLE001 - shown, never crashes TEN
            self._status.set(f"{type(exc).__name__}: {exc}")
        else:
            self._status.set(message or "Done.")
        self._refresh()

    # ------------------------------------------------------------------ #
    def _install(self) -> None:
        path = filedialog.askdirectory(parent=self, title="Choose the plugin folder")
        if path:
            self._guard(lambda: f"Installed {self.manager.install(path).id}.")

    def _update(self) -> None:
        plugin = self._selected()
        if not plugin or not plugin["valid"]:
            self._status.set("Select a valid plugin to update.")
            return
        path = filedialog.askdirectory(parent=self, title="Choose the newer plugin folder")
        if path:
            self._guard(lambda: f"Updated {self.manager.update(plugin['id'], path).id}.")

    def _enable(self) -> None:
        plugin = self._selected()
        if not plugin or not plugin["valid"]:
            self._status.set("Select a valid plugin to enable.")
            return
        self._guard(lambda: self.manager.enable(plugin["id"]) or f"Enabled {plugin['id']}.")

    def _disable(self) -> None:
        plugin = self._selected()
        if not plugin or not plugin["valid"]:
            self._status.set("Select a valid plugin to disable.")
            return
        self._guard(lambda: self.manager.disable(plugin["id"]) or f"Disabled {plugin['id']}.")

    def _uninstall(self) -> None:
        plugin = self._selected()
        if not plugin:
            self._status.set("Select a plugin to uninstall.")
            return
        self._guard(lambda: self.manager.uninstall(plugin["id"]) or f"Uninstalled {plugin['id']}.")

    # ------------------------------------------------------------------ #
    def _permissions(self) -> None:
        plugin = self._selected()
        if not plugin or not plugin["valid"]:
            self._status.set("Select a valid plugin to review its permissions.")
            return
        manifest = plugin["manifest"]
        dialog = tk.Toplevel(self)
        dialog.title(f"Permissions — {manifest.id}")
        dialog.configure(bg=P["bg"], padx=16, pady=14)
        tk.Label(
            dialog,
            text=f"{manifest.name} v{manifest.version} by {manifest.author}\n"
                 "Grant only what this plugin really needs:",
            bg=P["bg"], fg=P["text"], justify="left",
        ).pack(anchor="w")
        variables = {}
        for permission in sorted(KNOWN_PERMISSIONS):
            requested = permission in manifest.permissions
            variable = tk.BooleanVar(value=permission in plugin["granted"])
            variables[permission] = variable
            check = tk.Checkbutton(
                dialog, variable=variable, bg=P["bg"], fg=P["text"],
                selectcolor=P["surface_hi"],
                text=permission + ("" if requested else "  (not requested)"),
            )
            check.pack(anchor="w")
            if not requested:
                check.configure(state="disabled")

        def save() -> None:
            chosen = [p for p, v in variables.items() if v.get()]
            self.manager.grant(manifest.id, chosen)
            requested = set(manifest.permissions)
            self.manager.revoke(manifest.id, requested - set(chosen))
            dialog.destroy()
            self._status.set(f"Permissions for {manifest.id}: {', '.join(chosen) or 'none'}.")
            self._refresh()

        tk.Button(dialog, text="Save grants", command=save, bg=P["text"],
                  fg=P["inverse"], relief="flat", padx=12, pady=4).pack(anchor="w", pady=(10, 0))
