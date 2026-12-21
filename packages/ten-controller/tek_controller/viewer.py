"""Window VNC — lifecycle manager for the native Windows viewer window.

The guest display is shown in a *separate Windows window*, never in a browser
tab. The window lives in its own process (``python -m
tek_controller.viewer_host``) because pywebview owns a WinForms message loop
that cannot share the Tk main loop. A separate process also gives the exact
lifecycle the session needs: closing the window ends only that process, and the
QEMU session on the runtime is never touched.

Security:
  * the single-use kickoff URL is written to the child's stdin, so no token
    appears in the process command line;
  * the child logs to a file, never to the controller's event log, and the
    controller redacts URLs before surfacing any error text;
  * a fresh kickoff URL is minted by the caller for every launch, so a closed
    window can always be reopened.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

_LOG_NAME = "tek-viewer.log"
_LOG_TAIL_CHARS = 4000


@dataclass(frozen=True, slots=True)
class ViewerExit:
    """Why the viewer window went away."""

    returncode: int
    log_tail: str


class ViewerError(RuntimeError):
    """A viewer window could not be started (never a session-state change)."""


class ViewerLauncher:
    """Owns at most one viewer child process.

    All methods are called from the Tk main thread; ``poll()`` is non-blocking
    and is driven by ``root.after()`` in the app.
    """

    def __init__(
        self,
        *,
        popen_factory=subprocess.Popen,
        log_dir: Path | str | None = None,
    ) -> None:
        self._popen = popen_factory
        self._log_dir = Path(log_dir) if log_dir is not None else Path(tempfile.gettempdir())
        self._proc: subprocess.Popen | None = None
        self._log = None
        self._log_path: Path | None = None
        self.host = ""
        self.last_exit: ViewerExit | None = None

    # -- state ------------------------------------------------------------

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def log_path(self) -> Path | None:
        return self._log_path

    # -- lifecycle --------------------------------------------------------

    def launch(self, url: str, *, host: str = "", export_bridge: dict | None = None) -> None:
        """Open the viewer window on ``url`` (a fresh single-use kickoff URL)."""
        if self.is_running():
            raise ViewerError("The viewer window is already open.")
        self._reset()

        log_path = self._log_dir / _LOG_NAME
        try:
            log = open(log_path, "w", encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ViewerError(f"Cannot write the viewer log file: {exc}") from exc

        argv = [sys.executable, "-m", "tek_controller.viewer_host"]
        kwargs: dict = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.DEVNULL,
            "stderr": log,
            "text": True,
            "encoding": "utf-8",
        }
        if export_bridge:
            # url + token travel in the environment: never argv, never a log line.
            kwargs["env"] = {
                **os.environ, "TEN_EXPORT_BRIDGE": json.dumps(export_bridge),
            }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            proc = self._popen(argv, **kwargs)
        except OSError as exc:
            log.close()
            raise ViewerError(f"Could not start the native viewer: {exc}") from exc

        self._proc, self._log, self._log_path, self.host = proc, log, log_path, host
        self.last_exit = None
        try:
            assert proc.stdin is not None
            proc.stdin.write(url + "\n")
            proc.stdin.flush()
            proc.stdin.close()
        except (OSError, ValueError) as exc:
            self.close()
            raise ViewerError(f"Could not pass the session URL to the viewer: {exc}") from exc

    def poll(self) -> ViewerExit | None:
        """Return exit information once, when the viewer window has closed."""
        proc = self._proc
        if proc is None:
            return None
        code = proc.poll()
        if code is None:
            return None
        tail = self._log_tail()
        self._reset()
        self.last_exit = ViewerExit(returncode=code, log_tail=tail)
        return self.last_exit

    def close(self) -> None:
        """Close the viewer window. Never signals the runtime or the VM."""
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except (subprocess.TimeoutExpired, OSError):
                    pass
        self._reset()

    # -- internals --------------------------------------------------------

    def _reset(self) -> None:
        if self._log is not None:
            try:
                self._log.close()
            except OSError:
                pass
        self._proc = None
        self._log = None

    def _log_tail(self) -> str:
        if self._log is not None:
            try:
                self._log.flush()
            except OSError:
                pass
        if self._log_path is None:
            return ""
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-_LOG_TAIL_CHARS:].strip()
