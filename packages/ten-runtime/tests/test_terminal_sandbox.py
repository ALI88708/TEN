from __future__ import annotations

import os
from pathlib import Path

import pytest

from tek_runtime.terminal_sandbox import TerminalSandbox, TerminalSandboxError


def test_sandbox_mounts_only_workspace_as_writable_and_unshares_network(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.terminal_sandbox.shutil.which", lambda name: {"bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit"}.get(name))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sandbox = TerminalSandbox(workspace=str(workspace))
    try:
        command = sandbox.command()
        assert "--unshare-all" in command
        assert "--unshare-user" in command and "--unshare-net" in command
        assert ["--uid", "65534", "--gid", "65534"] == command[
            command.index("--uid"):command.index("--uid") + 4
        ]
        assert "--new-session" in command and "--clearenv" in command
        assert ["--cap-drop", "ALL"] == command[command.index("--cap-drop"):command.index("--cap-drop") + 2]
        assert "--size" in command and command[command.index("--size"):command.index("--size") + 3] == [
            "--size", "536870912", "--tmpfs",
        ]
        workspace_bind = command.index(str(workspace.resolve())) - 1
        assert ["--bind", str(workspace.resolve()), "/workspace"] == command[
            workspace_bind:workspace_bind + 3
        ]
        assert command.count("--bind") == 2  # ephemeral HOME plus selected workspace only
        # Read-only base system tools are visible, but the host root is never bound.
        assert ["--ro-bind", "/usr", "/usr"] == command[
            command.index("--ro-bind"):command.index("--ro-bind") + 3
        ]
        assert ["--ro-bind", "/", "/"] not in [command[i:i + 3] for i in range(len(command) - 2)]
        prlimit_index = command.index("--", command.index("--setenv", command.index("--chdir")))
        assert command[prlimit_index + 1] == "/usr/bin/prlimit"
        assert "--core=0:0" in command and "--cpu=7200:7200" in command
        assert "--fsize=2147483648:2147483648" in command and "--nofile=128:128" in command
        assert command[-4:] == ["/bin/bash", "--norc", "--noprofile", "-i"]
        assert "--setenv" in command and "HISTFILE" in command and "/dev/null" in command
    finally:
        sandbox.close()


def test_sandbox_refuses_to_start_without_bubblewrap(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr("tek_runtime.terminal_sandbox.shutil.which", lambda _name: None)
    with pytest.raises(TerminalSandboxError, match="refusing to start"):
        TerminalSandbox(workspace=str(workspace))


@pytest.mark.skipif(os.name != "posix", reason="Bubblewrap sandbox is POSIX-only")
def test_sandbox_rejects_broad_host_paths(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.terminal_sandbox.shutil.which", lambda name: {"bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit"}.get(name))
    for path in ("/", "/home", "/home/notebook-user", "/mnt"):
        with pytest.raises(TerminalSandboxError, match="too broad"):
            TerminalSandbox(workspace=path)


def test_environment_does_not_bind_provider_etc_as_a_whole(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.terminal_sandbox.shutil.which", lambda name: {"bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit"}.get(name))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sandbox = TerminalSandbox(workspace=str(workspace))
    try:
        command = sandbox.command()
        assert not any(command[i:i + 3] == ["--ro-bind", "/etc", "/etc"] for i in range(len(command) - 2))
        assert str(workspace.resolve()) in command
    finally:
        sandbox.close()
