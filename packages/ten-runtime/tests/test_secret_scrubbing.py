"""API/session secrets must not be inherited by guest-side child processes."""
from __future__ import annotations

import os

from tek_runtime.secret_store import sanitized_child_env


def test_child_environment_removes_all_ten_secret_material(monkeypatch):
    monkeypatch.setenv("TEN_SESSION_SECRET", "legacy-secret")
    monkeypatch.setenv("TEK_SESSION_SECRET", "legacy-secret-too")
    monkeypatch.setenv("TEN_API_KEY_BLOB", "managed-key-blob")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))

    child = sanitized_child_env()
    assert "TEN_SESSION_SECRET" not in child
    assert "TEK_SESSION_SECRET" not in child
    assert "TEN_API_KEY_BLOB" not in child
    assert child["PATH"] == os.environ["PATH"]
    # The scrubber must not weaken unrelated provider configuration.
    monkeypatch.setenv("TEN_STATE_DIR", "/tmp/ten-state")
    assert sanitized_child_env()["TEN_STATE_DIR"] == "/tmp/ten-state"


def test_qemu_process_gets_the_scrubbed_environment(monkeypatch):
    from tek_runtime import qemu

    captured = {}

    class FakeProcess:
        pid = 1234

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        captured.update(kwargs)
        return FakeProcess()

    monkeypatch.setattr(qemu, "_proc", None)
    monkeypatch.setattr(qemu.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(qemu.os.path, "exists", lambda path: True)
    monkeypatch.setattr(qemu, "_qmp", lambda *a, **k: {})
    monkeypatch.setattr(qemu, "ensure_uefi_firmware", lambda **kwargs: "/tmp/ovmf.fd")
    monkeypatch.setattr(qemu._tpm, "start", lambda: "/tmp/swtpm.sock")
    monkeypatch.setattr(qemu._tpm, "stop", lambda: None)
    monkeypatch.setenv("TEN_SESSION_SECRET", "must-not-reach-qemu")
    try:
        qemu.start("/tmp/os.iso", 1, 512, "password")
    except Exception:
        # Later monitor setup is irrelevant to this environment assertion.
        pass
    assert captured, "QEMU was not launched"
    assert "TEN_SESSION_SECRET" not in captured["env"]
