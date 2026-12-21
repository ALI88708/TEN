"""REAL Linux SENTRY integration tests.

Skipped unless TEN_SENTRY_REAL_TESTS=1. These tests create real TAP/nftables/
dnsmasq resources and therefore require CAP_NET_ADMIN. They were NOT executed on
the Windows development machine and are not simulated tests.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from tek_runtime.sentry import GatewayConfig, SentryGateway, detect_capabilities

pytestmark = pytest.mark.skipif(
    os.environ.get("TEN_SENTRY_REAL_TESTS") != "1",
    reason="real Linux network mutation requires TEN_SENTRY_REAL_TESTS=1",
)


@pytest.fixture
def gateway():
    capabilities = detect_capabilities()
    if not capabilities.full_secure_egress:
        pytest.skip(f"real SENTRY capabilities unavailable: {capabilities.missing}")
    with tempfile.TemporaryDirectory(prefix="ten-sentry-test-") as directory:
        gate = SentryGateway(
            runtime_id="rt_realtest", vm_id="vm_realtest",
            config=GatewayConfig.allocate(
                "rt_realtest", "vm_realtest", Path(directory), slot=1,
            ),
        )
        yield gate
        gate.stop()


def test_real_gateway_start_health_and_fail_closed_stop(gateway):
    status = gateway.start()
    assert status["state"] == "protected", status["reasons"]
    assert gateway.health()["firewall"] == "verified"
    assert "tap,id=sentry0" in " ".join(gateway.qemu_argv())
    stopped = gateway.stop()
    assert stopped["gateway"] == "inactive"
    with pytest.raises(Exception):
        gateway.qemu_argv()
