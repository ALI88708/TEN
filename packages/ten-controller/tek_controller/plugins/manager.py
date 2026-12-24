"""Plugin manager: install, grant, enable, disable, uninstall, update, audit.

A plugin is never trusted by installation alone: enabling requires an explicit
grant for every requested permission, the static policy is re-checked on every
load, and each API call is checked again at runtime. Plugins run in a separate
process (see process.py / host.py) and only see a JSON API, never the app.
"""
from __future__ import annotations

import json
import shutil
import threading
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from ..settings import SCALE_CHOICES, save_settings
from .manifest import ManifestError, PluginManifest, load_manifest
from .permissions import SUPPORTED_PERMISSIONS
from .policy import PolicyError, scan_source
from .process import PluginProcess


class PluginError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


_METHOD_PERMISSIONS = {
    "ui.register_page": "ui.register",
    "vm.status": "vm.read",
    "vm.action": "vm.manage",
    "storage.list_qcow2": "storage.read",
    "provider.info": "provider.read",
    "settings.get": "settings.read",
    "settings.set": "settings.write",
}


class PluginManager:
    def __init__(self, app, plugins_dir: str | Path) -> None:
        self.app = app
        self.plugins_dir = Path(plugins_dir)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.plugins_dir / "plugins.json"
        self.audit_path = self.plugins_dir / "audit.log"
        self._processes: dict[str, PluginProcess] = {}
        self._state = self._load_state()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    def _load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def _save_state(self) -> None:
        temp = self.plugins_dir / ".plugins.tmp"
        temp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
        temp.replace(self.state_path)

    def audit(self, text: str) -> None:
        line = f"{datetime.now(UTC).isoformat()} {text}\n"
        try:
            with self.audit_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass

    def _entry(self, plugin_id: str) -> dict:
        return self._state.setdefault(plugin_id, {"enabled": False, "granted": []})

    # ------------------------------------------------------------------ #
    def _manifest_for(self, plugin_id: str) -> PluginManifest:
        return load_manifest(self.plugins_dir / plugin_id / "manifest.json")

    @staticmethod
    def _scan_policy(path: Path) -> None:
        for source in sorted(path.rglob("*.py")):
            scan_source(source.read_text(encoding="utf-8", errors="replace"))

    def discover(self) -> list[dict]:
        found = []
        for child in sorted(self.plugins_dir.iterdir()):
            if not child.is_dir() or not (child / "manifest.json").exists():
                continue
            entry = self._entry(child.name)
            try:
                manifest = load_manifest(child / "manifest.json")
            except ManifestError as exc:
                found.append({
                    "id": child.name, "valid": False, "error": exc.message,
                    "enabled": False, "granted": [],
                })
                continue
            found.append({
                "id": manifest.id, "valid": True, "manifest": manifest,
                "enabled": bool(entry.get("enabled")),
                "granted": list(entry.get("granted", [])),
            })
        return found

    # ------------------------------------------------------------------ #
    def install(self, source_dir: str | Path) -> PluginManifest:
        source = Path(source_dir)
        manifest = load_manifest(source / "manifest.json")
        self._scan_policy(source)
        destination = self.plugins_dir / manifest.id
        if destination.exists():
            raise PluginError(
                "ALREADY_INSTALLED",
                f"{manifest.id} is already installed; use update instead.",
            )
        shutil.copytree(source, destination)
        self._entry(manifest.id)
        self._save_state()
        self.audit(f"installed {manifest.id} {manifest.version}")
        return manifest

    def update(self, plugin_id: str, source_dir: str | Path) -> PluginManifest:
        source = Path(source_dir)
        new = load_manifest(source / "manifest.json")
        if new.id != plugin_id:
            raise PluginError("ID_MISMATCH", "The update is for a different plugin id.")
        current = self._manifest_for(plugin_id)
        if tuple(new.version.split(".")) <= tuple(current.version.split(".")):
            raise PluginError(
                "NOT_NEWER", f"{new.version} is not newer than {current.version}.",
            )
        self._scan_policy(source)
        self.disable(plugin_id)
        destination = self.plugins_dir / plugin_id
        shutil.rmtree(destination)
        shutil.copytree(source, destination)
        self.audit(f"updated {plugin_id} {current.version} -> {new.version}")
        return new

    def grant(self, plugin_id: str, permissions) -> None:
        entry = self._entry(plugin_id)
        entry["granted"] = sorted(set(entry.get("granted", [])) | set(permissions))
        self._save_state()
        self.audit(f"granted {plugin_id}: {', '.join(sorted(permissions))}")

    def revoke(self, plugin_id: str, permissions) -> None:
        entry = self._entry(plugin_id)
        entry["granted"] = sorted(set(entry.get("granted", [])) - set(permissions))
        self._save_state()
        self.audit(f"revoked {plugin_id}: {', '.join(sorted(permissions))}")

    # ------------------------------------------------------------------ #
    def enable(self, plugin_id: str) -> None:
        manifest = self._manifest_for(plugin_id)
        self._scan_policy(self.plugins_dir / plugin_id)
        requested = set(manifest.permissions)
        unsupported = sorted(requested - SUPPORTED_PERMISSIONS)
        if unsupported:
            raise PluginError(
                "UNSUPPORTED_PERMISSIONS",
                "The current plugin API does not implement: " + ", ".join(unsupported),
                {"permissions": unsupported},
            )
        missing = sorted(requested - set(self._entry(plugin_id).get("granted", [])))
        if missing:
            raise PluginError(
                "PERMISSION_REQUIRED",
                "Grant these permissions before enabling: " + ", ".join(missing),
                {"permissions": missing},
            )
        self.disable(plugin_id)
        self._processes[plugin_id] = PluginProcess(self, manifest, self.plugins_dir / plugin_id)
        self._entry(plugin_id)["enabled"] = True
        self._save_state()
        self.audit(f"enabled {plugin_id}")

    def disable(self, plugin_id: str) -> None:
        process = self._processes.pop(plugin_id, None)
        if process is not None:
            process.stop()
        if plugin_id in self._state:
            self._state[plugin_id]["enabled"] = False
            self._save_state()

    def uninstall(self, plugin_id: str) -> None:
        self.disable(plugin_id)
        destination = (self.plugins_dir / plugin_id).resolve()
        if destination.parent != self.plugins_dir.resolve():
            raise PluginError("BAD_PATH", "Refusing to remove a path outside the plugin directory.")
        if destination.exists():
            shutil.rmtree(destination)
        self._state.pop(plugin_id, None)
        self._save_state()
        self.audit(f"uninstalled {plugin_id}")

    # ------------------------------------------------------------------ #
    def _api_call(self, manifest: PluginManifest, message: dict) -> dict:
        request_id = message.get("id")
        method = message.get("method", "")
        params = message.get("params", {})
        permission = _METHOD_PERMISSIONS.get(method)
        if permission is None:
            return {"id": request_id, "error": {"code": "UNKNOWN_API", "message": method}}
        if permission not in self._entry(manifest.id).get("granted", []):
            self.audit(f"DENIED {manifest.id}: {method} ({permission})")
            return {"id": request_id, "error": {
                "code": "PLUGIN_PERMISSION_DENIED",
                "message": f"Permission denied: {permission}",
            }}
        self.audit(f"api {manifest.id}: {method}")
        try:
            result = self._dispatch(manifest, method, params)
        except Exception as exc:  # noqa: BLE001 - plugin gets a clean error, TEN stays up
            return {"id": request_id, "error": {
                "code": "API_ERROR", "message": f"{type(exc).__name__}: {exc}",
            }}
        return {"id": request_id, "result": result}

    def _dispatch(self, manifest: PluginManifest, method: str, params: dict) -> dict:
        if method == "vm.status":
            descriptor = self.app.descriptor
            return {
                "connected": bool(getattr(self.app, "_live_host", "")),
                "session_state": self.app.session.state.value,
                "guest_os": descriptor.guest.os if descriptor else None,
                "guest_state": descriptor.guest.state if descriptor else None,
                "runtime_version": descriptor.runtime_version if descriptor else None,
            }
        if method == "vm.action":
            action = params.get("action")
            if action not in ("reset", "shutdown", "export"):
                raise PluginError("BAD_ACTION", "Only reset, shutdown and export are allowed.")
            self.app.vm_action(action)
            return {"accepted": action}
        if method == "storage.list_qcow2":
            from ..qcow2 import list_library

            return {"disks": [
                {
                    "name": info.path.name,
                    "virtual_size_gb": info.virtual_size_gb,
                    "file_size_mb": info.file_size_mb,
                    "version": info.version,
                    "warnings": list(info.warnings),
                }
                for info in list_library()
            ]}
        if method == "provider.info":
            environment = self.app.descriptor.environment if self.app.descriptor else None
            if environment is None:
                return {"provider": None, "capabilities": {}}
            return {
                "provider": environment.display_name,
                "capabilities": dict(environment.features),
            }
        if method == "settings.get":
            return asdict(self.app.settings)
        if method == "settings.set":
            values = params.get("values", {})
            allowed = {"fit_display", "scale_percent", "show_grid"}
            unknown = sorted(set(values) - allowed)
            if unknown:
                raise PluginError("BAD_SETTING", f"Not writable by plugins: {', '.join(unknown)}")
            if "scale_percent" in values and values["scale_percent"] not in SCALE_CHOICES:
                raise PluginError("BAD_SETTING", "scale_percent must be one of the UI scales.")
            self.app.settings = replace(self.app.settings, **values)
            save_settings(self.app.settings_path, self.app.settings)
            return asdict(self.app.settings)
        if method == "ui.register_page":
            return self._on_ui_thread(lambda: self._register_page(manifest, params))
        raise PluginError("UNKNOWN_API", method)

    def _send_ui_action(self, plugin_id: str, action: str, values: dict) -> None:
        process = self._processes.get(plugin_id)
        if process is not None:
            process._send({"event": "ui_action", "action": action, "values": values})

    def _on_ui_thread(self, function):
        if threading.current_thread() is threading.main_thread():
            return function()
        done = threading.Event()
        box: dict = {}

        def run() -> None:
            try:
                box["result"] = function()
            except Exception as exc:  # noqa: BLE001 - returned to the plugin
                box["error"] = exc
            finally:
                done.set()

        # app.post marshals onto the main thread even when no mainloop is
        # running; root.after() from this reader thread would raise
        # RuntimeError: main thread is not in main loop.
        self.app.post(run)
        if not done.wait(timeout=30):
            raise PluginError("UI_TIMEOUT", "The UI did not answer in time.")
        if "error" in box:
            raise box["error"]
        return box["result"]

    def _register_page(self, manifest: PluginManifest, params: dict) -> dict:
        from .ui_spec import PluginPage

        page = PluginPage(
            self.app.root,
            title=params.get("title", "Plugin"),
            subtitle=params.get("subtitle", ""),
            widgets=params.get("widgets", []),
            on_action=lambda action, values: self._send_ui_action(
                manifest.id, action, values,
            ),
        )
        return {"page_id": page.page_id}

    # ------------------------------------------------------------------ #
    def info(self) -> dict:
        plugins = self.discover()
        return {
            "Installed Plugins": str(len(plugins)),
            "Enabled Plugins": str(sum(1 for p in plugins if p["enabled"])),
            "Plugin System": "Process-isolated, permission-gated",
        }

    def close(self) -> None:
        for plugin_id in list(self._processes):
            self.disable(plugin_id)
