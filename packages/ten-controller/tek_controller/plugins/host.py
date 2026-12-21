"""Child process entry point for one plugin (``python -m ...host <dir>``).

Only this module touches plugin code. The plugin receives a ``PluginApi``
whose every method is a request to the parent over stdio; it never receives
the TEN app, a secret, a cookie, or user input events.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path

from .manifest import load_manifest


class ApiError(RuntimeError):
    pass


class _Channel:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[int, dict] = {}
        self._next_id = 0
        self.action_handler = None
        self._write_lock = threading.Lock()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("event") == "ui_action" and self.action_handler is not None:
                # Never run plugin code on the reader thread: its own API calls
                # would deadlock waiting for a response this thread must read.
                threading.Thread(
                    target=self.action_handler,
                    args=(message.get("action", ""), message.get("values", {})),
                    daemon=True,
                ).start()
                continue
            request_id = message.get("id")
            if request_id is None:
                continue
            with self._lock:
                waiter = self._pending.pop(request_id, None)
                if waiter is not None:
                    waiter["response"] = message
                    waiter["event"].set()

    def call(self, method: str, params: dict | None = None) -> dict:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            waiter = {"event": threading.Event(), "response": None}
            self._pending[request_id] = waiter
        self._send({"id": request_id, "method": method, "params": params or {}})
        if not waiter["event"].wait(timeout=60):
            raise ApiError(f"TEN did not answer {method} in time.")
        response = waiter["response"]
        if "error" in response:
            raise ApiError(response["error"].get("message", "TEN API error"))
        return response.get("result", {})

    def _send(self, message: dict) -> None:
        with self._write_lock:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()

    def log(self, text: str) -> None:
        self._send({"event": "log", "text": str(text)})


class _Namespace:
    def __init__(self, channel: _Channel, prefix: str) -> None:
        self._channel = channel
        self._prefix = prefix

    def _call(self, method: str, params: dict | None = None) -> dict:
        return self._channel.call(f"{self._prefix}.{method}", params)


class _Ui(_Namespace):
    def register_page(self, title: str, subtitle: str, widgets: list) -> dict:
        return self._call("register_page", {
            "title": title, "subtitle": subtitle, "widgets": widgets,
        })


class _Vm(_Namespace):
    def status(self) -> dict:
        return self._call("status")

    def action(self, action: str) -> dict:
        return self._call("action", {"action": action})


class _Storage(_Namespace):
    def list_qcow2(self) -> dict:
        return self._call("list_qcow2")


class _Provider(_Namespace):
    def info(self) -> dict:
        return self._call("info")


class _Settings(_Namespace):
    def get(self) -> dict:
        return self._call("get")

    def set(self, values: dict) -> dict:
        return self._call("set", {"values": values})


class PluginApi:
    """The only surface a plugin can touch."""

    def __init__(self, channel: _Channel) -> None:
        self.ui = _Ui(channel, "ui")
        self.vm = _Vm(channel, "vm")
        self.storage = _Storage(channel, "storage")
        self.provider = _Provider(channel, "provider")
        self.settings = _Settings(channel, "settings")
        self._channel = channel

    def log(self, text: str) -> None:
        self._channel.log(text)

    def on_action(self, handler) -> None:
        """Register the callback for declarative-UI button events."""
        self._channel.action_handler = handler


def _load_module(path: Path, plugin_id: str):
    spec = importlib.util.spec_from_file_location(f"ten_plugin_{plugin_id}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load plugin module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    plugin_dir = Path(sys.argv[1])
    manifest = load_manifest(plugin_dir / "manifest.json")
    channel = _Channel()
    api = PluginApi(channel)
    try:
        module = _load_module(plugin_dir / manifest.entry_module, manifest.id)
        getattr(module, manifest.entry_callable)(api)
    except Exception as exc:  # noqa: BLE001 - reported to the parent, never swallowed
        channel._send({"event": "plugin_error", "error": f"{type(exc).__name__}: {exc}"})
        return 1
    # Stay alive for future events until the parent closes the channel.
    try:
        channel._reader.join()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
