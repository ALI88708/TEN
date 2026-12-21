"""Regression tests for independent SENTRY security review findings."""
from __future__ import annotations

import ipaddress

from tek_runtime.sentry.gateway import GatewayConfig, SentryGateway
from tek_runtime.sentry.policy import SentryPolicy
from tests.sentry.test_gateway import FakeProcess, FakeRunner, full_caps


def make_gate(tmp_path, runner=None, process=None, *, runtime="rt_a", vm="vm_a", slot=1):
    runner = runner or FakeRunner()
    process = process or FakeProcess()
    gate = SentryGateway(
        runtime_id=runtime, vm_id=vm,
        config=GatewayConfig.allocate(runtime, vm, tmp_path, slot=slot),
        capabilities=full_caps(), runner=runner,
        process_factory=lambda *a, **k: process,
    )
    return gate, runner, process


def test_health_requires_actual_rules_not_only_table_existence(tmp_path):
    gate, runner, _ = make_gate(tmp_path)
    gate.start()
    assert gate.active
    runner.list_output = "table inet partially-flushed { }"
    status = gate.health()
    assert status["state"] == "failed"
    assert gate.active is False


def test_protocol_switches_are_enforced():
    script = SentryPolicy(tcp=False, udp=False, quic=False, icmp=False).nftables_rules(
        table="ts_test", tap_name="ts0", guest_subnet="10.128.0.0/30",
    )
    assert "meta l4proto { tcp, udp, icmp } accept" not in script
    assert "icmp type echo-request" not in script
    script = SentryPolicy(quic=False).nftables_rules(
        table="ts_test", tap_name="ts0", guest_subnet="10.128.0.0/30",
    )
    assert "udp dport 443 drop" in script


def test_guest_source_and_gateway_dns_destinations_are_pinned():
    script = SentryPolicy().nftables_rules(
        table="ts_test", tap_name="ts0", guest_subnet="10.128.0.0/30",
    )
    assert "ip saddr != 10.128.0.2 drop" in script
    assert "ip daddr 10.128.0.1 tcp dport 53 accept" in script
    assert "ip daddr 10.128.0.1 udp dport 53 accept" in script
    assert 'iifname "ts0" ip saddr 10.128.0.2' in script


def test_default_vms_do_not_share_a_subnet(tmp_path):
    first = GatewayConfig.allocate("rt_a", "vm_a", tmp_path)
    second = GatewayConfig.allocate("rt_b", "vm_b", tmp_path)
    assert first.subnet != second.subnet


def test_forwarding_is_restored_only_after_the_last_vm_stops(tmp_path):
    first, runner_a, _ = make_gate(tmp_path, runtime="rt_a", vm="vm_a")
    second, runner_b, _ = make_gate(tmp_path, runtime="rt_b", vm="vm_b")
    first.start()
    second.start()
    first.stop()
    assert runner_a.ip_forward == "1"
    second.stop()
    assert runner_b.ip_forward == "0"


def test_cleanup_failure_is_not_reported_as_fail_closed(tmp_path):
    runner = FakeRunner(fail_contains=["ip link del"])
    gate, runner, _ = make_gate(tmp_path, runner)
    gate.start()
    status = gate.stop()
    assert status["state"] == "failed"
    assert status["isolation"] == "cleanup-failed"
    assert gate.config.state_path.exists(), "ownership state is needed for recovery"


def test_dnsmasq_keeps_privilege_dropping_and_private_config(tmp_path):
    import os

    gate, _, process = make_gate(tmp_path)
    gate.start()
    # The process factory is inspected through the gateway's recorded command.
    assert gate._dnsmasq_args[0] == "dnsmasq"
    assert "--keep-in-foreground" in gate._dnsmasq_args
    assert "--no-daemon" not in gate._dnsmasq_args
    if os.name == "posix":
        assert gate.config.run_dir.stat().st_mode & 0o777 == 0o700


def test_corrupt_forwarding_registry_fails_closed(tmp_path):
    (tmp_path / "ip_forward.json").write_text("not-json", encoding="utf-8")
    gate, runner, _ = make_gate(tmp_path)
    status = gate.start()
    assert status["state"] == "failed"
    assert gate.active is False
    assert any("ip link del" in command for command in runner.commands())


def test_health_detects_deleting_the_protected_destination_drop(tmp_path):
    gate, runner, _ = make_gate(tmp_path)
    gate.start()
    runner.list_output = runner.last_rules.replace("ip daddr @protected drop", "")
    assert gate.health()["state"] == "failed"


def test_ambiguous_cleanup_inspection_is_not_absence(tmp_path):
    gate, runner, _ = make_gate(tmp_path)
    gate.start()
    runner.fail_contains = ["ip link show"]
    status = gate.stop()
    assert status["isolation"] == "cleanup-failed"
    assert gate.config.state_path.exists()


def test_surviving_dnsmasq_keeps_its_pid_in_failure_state(tmp_path):
    class StubbornProcess(FakeProcess):
        def poll(self):
            return None  # survives terminate/kill

    gate, _, process = make_gate(tmp_path, process=StubbornProcess())
    gate.start()
    status = gate.stop()
    assert status["isolation"] == "cleanup-failed"
    import json
    state = json.loads(gate.config.state_path.read_text(encoding="utf-8"))
    assert state["dnsmasq_pid"] == process.pid


def test_failed_forwarding_sysctl_rolls_back_ownership(tmp_path):
    runner = FakeRunner(fail_contains=["net.ipv4.ip_forward=1"])
    gate, runner, _ = make_gate(tmp_path, runner)
    assert gate.start()["state"] == "failed"
    import json
    registry_path = tmp_path / "ip_forward.json"
    if registry_path.exists():
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        assert gate.config.state_path.name not in registry["owners"]


def test_protected_networks_are_normalized_without_overlaps():
    networks = SentryPolicy(
        extra_protected_networks=("240.0.0.0/4", "255.255.255.255/32"),
    ).protected_networks()
    assert all(isinstance(n, ipaddress.IPv4Network) for n in networks)
    script = SentryPolicy().nftables_rules(
        table="ts_test", tap_name="ts0", guest_subnet="10.128.0.0/30",
    )
    assert "auto-merge" in script
    assert script.count("255.255.255.255/32") == 0
