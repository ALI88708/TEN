"""Loopback export bridge between the guest display window and the Controller.

The display window is a WebView2 page served by the runtime; it cannot hold the
session secret. It calls a pywebview API in its host process, which forwards to
this token-guarded 127.0.0.1 bridge. All signed work stays in the Controller.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tek_controller.export_bridge import ExportBridge


def call(base: str, path: str, token: str, *, method="GET"):
    request = urllib.request.Request(
        base + path, method=method, headers={"X-TEN-Bridge": token},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def wait_status(base, token, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code, payload = call(base, "/export/status", token)
        assert code == 200
        if predicate(payload):
            return payload
        time.sleep(0.02)
    raise AssertionError("bridge never reached the expected status")


def test_bridge_rejects_a_missing_or_wrong_token():
    bridge = ExportBridge(lambda progress: Path("x"))
    info = bridge.start()
    base, token = info["url"], info["token"]
    try:
        code, _ = call(base, "/export/status", "wrong")
        assert code == 403
        request = urllib.request.Request(base + "/export/status", method="GET")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(request, timeout=5)
        assert exc.value.code == 403
    finally:
        bridge.stop()


def test_bridge_reports_idle_running_and_done():
    release = threading.Event()
    started = threading.Event()
    seen = []

    def runner(progress):
        progress("Exporting the disk on the runtime…", None)
        started.set()
        release.wait(5)
        progress("Downloading…", 50)
        return Path("C:/Users/me/Documents/TEN QCOW2 FILES")

    bridge = ExportBridge(runner)
    info = bridge.start()
    base, token = info["url"], info["token"]
    try:
        code, idle = call(base, "/export/status", token)
        assert code == 200 and idle["state"] == "idle"
        assert idle.get("folder") in (None, "")

        code, running = call(base, "/export/start", token, method="POST")
        assert code == 202
        assert started.wait(5)
        assert running["state"] in ("idle", "running")
        code, status = call(base, "/export/status", token)
        assert status["state"] == "running"

        release.set()
        done = wait_status(base, token, lambda payload: payload["state"] == "done")
        assert "TEN QCOW2 FILES" in done["folder"]
        assert done["message"]

        # A second start after completion reuses the finished result.
        code, again = call(base, "/export/start", token, method="POST")
        assert code == 200 and again["state"] == "done"
    finally:
        bridge.stop()


def test_bridge_reports_a_failed_export_with_its_code():
    def runner(progress):
        raise RuntimeError("VM_MUST_BE_STOPPED: shut the guest down first")

    bridge = ExportBridge(runner)
    info = bridge.start()
    try:
        call(info["url"], "/export/start", info["token"], method="POST")
        failed = wait_status(info["url"], info["token"],
                             lambda payload: payload["state"] == "error")
        assert "VM_MUST_BE_STOPPED" in failed["message"]
    finally:
        bridge.stop()
