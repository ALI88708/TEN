"""Parent-side handle for one isolated plugin process.

The child runs plugin code in a separate Python process and talks JSON lines
over stdio. The parent checks every API call against the plugin's granted
permissions (see manager._api_call) before anything happens, so a plugin cannot
reach TEN internals directly: it only ever sees the API proxy in the child.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path


def _child_env() -> dict:
    """Minimal environment for a plugin process.

    A plugin child must not inherit TEN_* variables or any credentials the
    user happens to keep in the Controller's environment.
    """
    keep = ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "PYTHONIOENCODING")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    # The child runs `python -m tek_controller.plugins.host`; make the host
    # package (and its ten-core sibling, when running from a source tree)
    # importable regardless of the parent's working directory. Without this
    # the child dies on import whenever cwd is not the package directory.
    roots: list[str] = []
    try:
        package_root = Path(__file__).resolve().parents[2]
        roots.append(str(package_root))
        sibling_core = package_root.parent / "ten-core"
        if sibling_core.is_dir():
            roots.append(str(sibling_core))
    except (OSError, IndexError):
        pass  # exotic layouts: keep the previous minimal behaviour
    if roots:
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (*roots, existing) if part
        )
    return env


class PluginProcess:
    def __init__(self, manager, manifest, path) -> None:
        self.manager = manager
        self.manifest = manifest
        self.path = path
        self._write_lock = threading.Lock()
        self.alive = True
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "tek_controller.plugins.host", str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=_child_env(),
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr_reader.start()

    # ------------------------------------------------------------------ #
    def _read_loop(self) -> None:
        try:
            for line in self._proc.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if "method" in message:
                    response = self.manager._api_call(self.manifest, message)
                    self._send(response)
                elif message.get("event") == "log":
                    self.manager.audit(f"[{self.manifest.id}] {message.get('text', '')}")
                elif message.get("event") == "plugin_error":
                    self.manager.audit(f"[{self.manifest.id}] ERROR {message.get('error')}")
        except (OSError, ValueError):
            pass
        self.alive = False

    def _read_stderr(self) -> None:
        try:
            for line in self._proc.stderr:
                self.manager.audit(f"[{self.manifest.id}] stderr: {line.strip()}")
        except OSError:
            pass

    def _send(self, message: dict) -> None:
        if self._proc.stdin is None or self._proc.stdin.closed:
            return
        try:
            with self._write_lock:
                self._proc.stdin.write(json.dumps(message) + "\n")
                self._proc.stdin.flush()
        except OSError:
            self.alive = False

    # ------------------------------------------------------------------ #
    def stop(self) -> None:
        self.alive = False
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            try:
                self._proc.kill()
            except OSError:
                pass
