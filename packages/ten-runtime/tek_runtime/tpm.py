"""Lifecycle for the optional swtpm TPM 2.0 emulator.

The emulator is started only for guests that request TPM. State lives in a
private per-VM directory and is not deleted on stop, so a pre-existing state
can be reused by a later restoration workflow.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time

from .secret_store import sanitized_child_env


class TPMError(RuntimeError):
    pass


_proc: subprocess.Popen | None = None
_state_dir: str | None = None
_socket_path: str | None = None


def start(state_dir: str | None = None) -> str:
    global _proc, _state_dir, _socket_path
    if _proc is not None and _proc.poll() is None and _socket_path:
        return _socket_path
    executable = shutil.which("swtpm")
    if not executable:
        raise TPMError(
            "swtpm is required for a TPM 2.0 guest but was not found on PATH. "
            "Install swtpm in the remote environment or disable TPM for a guest that does not require it."
        )
    _state_dir = state_dir or tempfile.mkdtemp(prefix="ten-swtpm-")
    os.makedirs(_state_dir, mode=0o700, exist_ok=True)
    _socket_path = os.path.join(_state_dir, "swtpm.sock")
    command = [
        executable, "socket", "--tpm2",
        "--tpmstate", f"dir={_state_dir}",
        "--ctrl", f"type=unixio,path={_socket_path}",
    ]
    try:
        _proc = subprocess.Popen(
            command, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=sanitized_child_env(),
        )
    except OSError as exc:
        raise TPMError(f"Could not start swtpm: {exc}") from exc
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        # Check the process first: a stale socket from an earlier run is not
        # evidence that this new emulator is alive.
        if _proc.poll() is not None:
            break
        if os.path.exists(_socket_path):
            return _socket_path
        time.sleep(0.05)
    stop()
    raise TPMError("swtpm did not create its control socket within 5 seconds.")


def stop() -> None:
    global _proc, _state_dir, _socket_path
    if _proc is not None and _proc.poll() is None:
        _proc.terminate()
        try:
            _proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _proc.kill()
            _proc.wait(timeout=2)
    _proc = None
    _state_dir = None
    _socket_path = None
