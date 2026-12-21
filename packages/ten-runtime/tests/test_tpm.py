from __future__ import annotations

import os

import pytest

import tek_runtime.qemu as qemu
import tek_runtime.tpm as tpm


def test_swtpm_command_uses_private_state_and_unix_control_socket(tmp_path, monkeypatch):
    commands = []
    socket_path = tmp_path / "state" / "swtpm.sock"

    class Proc:
        pid = 123
        def poll(self):
            return None
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    def popen(cmd, **kwargs):
        commands.append(cmd)
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        socket_path.touch()
        return Proc()

    monkeypatch.setattr(tpm.shutil, "which", lambda name: "/usr/bin/swtpm")
    monkeypatch.setattr(tpm.subprocess, "Popen", popen)
    monkeypatch.setattr(tpm, "_proc", None)
    monkeypatch.setattr(tpm, "_state_dir", None)
    result = tpm.start(state_dir=str(tmp_path / "state"))
    assert result == str(socket_path)
    command = commands[0]
    assert command[:3] == ["/usr/bin/swtpm", "socket", "--tpm2"]
    assert f"dir={tmp_path / 'state'}" in command
    assert any(arg.startswith("type=unixio,path=") for arg in command)
    tpm.stop()


def test_stale_socket_and_dead_swtpm_do_not_fake_a_ready_tpm(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    (state / "swtpm.sock").touch()

    class DeadProc:
        def poll(self):
            return 1
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return 1
        def kill(self):
            pass

    monkeypatch.setattr(tpm.shutil, "which", lambda name: "/usr/bin/swtpm")
    monkeypatch.setattr(tpm.subprocess, "Popen", lambda *a, **k: DeadProc())
    monkeypatch.setattr(tpm, "_proc", None)
    monkeypatch.setattr(tpm, "_state_dir", None)
    monkeypatch.setattr(tpm.time, "monotonic", lambda: 100.0)
    with pytest.raises(tpm.TPMError):
        tpm.start(state_dir=str(state))


def test_tpm_is_an_explicit_capability_error_when_swtpm_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(tpm.shutil, "which", lambda name: None)
    with pytest.raises(tpm.TPMError, match="swtpm"):
        tpm.start(state_dir=str(tmp_path / "state"))


def test_qemu_tpm_arguments_use_the_emulator_socket(monkeypatch):
    assert qemu.tpm_argv("/tmp/swtpm.sock") == [
        "-chardev", "socket,id=chrtpm,path=/tmp/swtpm.sock",
        "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
        "-device", "tpm-tis,tpmdev=tpm0",
    ]


def test_secure_boot_requires_secure_ovmf(monkeypatch):
    monkeypatch.setattr(qemu, "_find_ovmf", lambda secure=False: None)
    monkeypatch.setattr(qemu.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1})())
    with pytest.raises(RuntimeError, match="Secure Boot"):
        qemu.ensure_uefi_firmware(secure_boot=True)
