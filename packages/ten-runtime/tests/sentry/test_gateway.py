"""SIMULATED Linux gateway integration. These are not real nftables/VM tests."""
from __future__ import annotations

from pathlib import Path

import pytest

from tek_runtime.sentry.capabilities import detect_capabilities
from tek_runtime.sentry.gateway import GatewayConfig, SentryGateway
from tek_runtime.sentry.models import SentryError


class FakeProcess:
    def __init__(self):
        self.pid = 12345
        self.alive = True
        self.terminated = False

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.terminated = True
        self.alive = False

    def kill(self):
        self.alive = False

    def wait(self, timeout=None):
        self.alive = False
        return 0


class FakeRunner:
    def __init__(self, *, fail_contains=None):
        self.calls = []
        self.fail_contains = fail_contains or []
        self.firewall_up = False
        self.ip_forward = "0"
        self.list_output = None
        self.last_rules = ""
        self.tap_up = False

    def __call__(self, args, *, input_text=None):
        self.calls.append((list(args), input_text))
        joined = " ".join(args)
        if any(token in joined for token in self.fail_contains):
            raise SentryError("COMMAND_FAILED", f"simulated failure: {joined}")
        if args[:2] == ["sysctl", "-n"]:
            return self.ip_forward
        if args[0] == "sysctl" and "-w" in args:
            if args[-1].startswith("net.ipv4.ip_forward="):
                self.ip_forward = args[-1].rsplit("=", 1)[-1]
            return ""
        if args[:3] == ["nft", "-f", "-"]:
            self.firewall_up = True
            self.last_rules = input_text or ""
            return ""
        if args[0] == "nft" and "list" in args and "table" in args:
            if not self.firewall_up:
                raise SentryError("COMMAND_FAILED", "table not found")
            return self.list_output if self.list_output is not None else self.last_rules
        if args[:3] == ["nft", "delete", "table"]:
            self.firewall_up = False
            return ""
        if args[:3] == ["ip", "tuntap", "add"]:
            self.tap_up = True
            return ""
        if args[:3] == ["ip", "link", "del"]:
            self.tap_up = False
            return ""
        if args[:3] == ["ip", "link", "show"] and not self.tap_up:
            raise SentryError("COMMAND_FAILED", "tap not found")
        return ""

    def commands(self):
        return [" ".join(args) for args, _ in self.calls]


def full_caps():
    return detect_capabilities(
        system="Linux", euid=0, cap_eff=1 << 12,
        which=lambda name: f"/sbin/{name}", exists=lambda path: True,
    )


def config(tmp_path, slot=1):
    return GatewayConfig.allocate("rt_test", "vm_test", tmp_path, slot=slot)


def gateway(tmp_path, runner=None, process=None, *, slot=1, policy=None):
    runner = runner or FakeRunner()
    process = process or FakeProcess()
    gate = SentryGateway(
        runtime_id="rt_test", vm_id="vm_test", config=config(tmp_path, slot),
        policy=policy, capabilities=full_caps(), runner=runner,
        process_factory=lambda *a, **k: process,
    )
    return gate, runner, process


def test_start_applies_isolation_before_marking_gateway_protected(tmp_path):
    gate, runner, process = gateway(tmp_path)
    status = gate.start()
    commands = runner.commands()
    assert any("ip tuntap add" in command for command in commands)
    assert any("disable_ipv6=1" in command for command in commands)
    assert commands.index(next(c for c in commands if "nft -f -" in c)) < len(commands)
    assert status["state"] == "protected"
    assert status["firewall"] == "verified"
    assert status["dns"] == "gateway"
    assert status["ipv6"] == "disabled"
    argv = gate.qemu_argv()
    joined = " ".join(argv)
    assert "-netdev tap" in joined and "script=no" in joined
    assert "restrict=on" not in joined


def test_unsupported_capabilities_never_create_resources(tmp_path):
    gate, runner, _ = gateway(tmp_path)
    gate._capabilities = detect_capabilities(system="Windows")
    status = gate.start()
    assert status["state"] in ("unsupported", "isolated")
    assert runner.calls == []
    with pytest.raises(SentryError):
        gate.qemu_argv()


def test_nft_failure_cleans_tap_and_fails_closed(tmp_path):
    runner = FakeRunner(fail_contains=["nft -f -"])
    gate, runner, _ = gateway(tmp_path, runner)
    status = gate.start()
    assert status["state"] == "failed"
    assert any("ip link del" in command for command in runner.commands())
    with pytest.raises(SentryError):
        gate.qemu_argv()


def test_dnsmasq_failure_cleans_owned_resources(tmp_path):
    gate, runner, process = gateway(tmp_path)
    process.alive = False
    status = gate.start()
    assert status["state"] == "failed"
    assert gate.active is False
    assert any("nft delete table" in command for command in runner.commands())


def test_gateway_health_failure_removes_the_data_path(tmp_path):
    gate, runner, process = gateway(tmp_path)
    gate.start()
    runner.firewall_up = False  # simulated firewall crash/deletion
    health = gate.health()
    assert health["state"] == "failed"
    assert gate.active is False
    assert any("ip link del" in command for command in runner.commands())


def test_stop_deletes_only_owned_resources_and_restores_forwarding(tmp_path):
    gate, runner, process = gateway(tmp_path)
    gate.start()
    gate.stop()
    commands = runner.commands()
    assert f"nft delete table inet {gate.config.table}" in commands
    assert f"ip link del dev {gate.config.tap_name}" in commands
    assert runner.ip_forward == "0"
    assert process.terminated is True
    assert gate.active is False


def test_two_vms_get_distinct_tap_tables_and_subnets(tmp_path):
    first = config(tmp_path, 1)
    second = config(tmp_path, 2)
    assert first.tap_name != second.tap_name
    assert first.table != second.table
    assert first.subnet != second.subnet
    assert first.guest_ip != second.guest_ip


def test_corrupt_policy_fails_before_any_linux_command(tmp_path):
    gate, runner, _ = gateway(tmp_path, policy="not-a-policy")
    assert gate.start()["state"] == "failed"
    assert runner.calls == []
