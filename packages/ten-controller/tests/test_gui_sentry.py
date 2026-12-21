"""Real Tk presentation of SENTRY state; not a network enforcement test."""
from __future__ import annotations

import time

import pytest

tk = pytest.importorskip("tkinter")

from tek_controller.app import TekControllerApp


@pytest.fixture
def app(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    controller = TekControllerApp(root, settings_path=tmp_path / "s.json", create_delay_ms=0)
    yield controller
    root.destroy()


def test_control_panel_shows_real_sentry_health_not_a_protected_claim(app):
    view = app.control_panel_view
    view._update({
        "cpu": {}, "ram": {}, "disk": {}, "gpu": None, "qemu": {}, "procs": [],
        "sentry": {
            "state": "protected", "gateway": "active", "firewall": "verified",
            "internet": "public-egress", "ipv4": "enabled", "ipv6": "disabled",
            "dns": "gateway", "capabilities": {"mode": "full_secure_egress_available"},
        },
    })
    cards = view._cards
    assert cards[9]._v.cget("text") == "protected"
    assert cards[10]._v.cget("text") == "active"
    assert cards[11]._v.cget("text") == "verified"
    assert cards[12]._v.cget("text") == "public-egress"
    assert cards[13]._v.cget("text") == "enabled"
    assert cards[14]._v.cget("text") == "disabled"
    assert cards[15]._v.cget("text") == "gateway"


def test_control_panel_does_not_claim_protection_when_sentry_failed(app):
    view = app.control_panel_view
    view._update({
        "cpu": {}, "ram": {}, "disk": {}, "gpu": None, "qemu": {}, "procs": [],
        "sentry": {
            "state": "failed", "gateway": "inactive", "firewall": "not-verified",
            "internet": "isolated", "ipv4": "isolated", "ipv6": "disabled",
            "dns": "unavailable", "capabilities": {"missing": ["CAP_NET_ADMIN"]},
            "reasons": ["firewall setup failed"],
        },
    })
    cards = view._cards
    assert cards[9]._v.cget("text") == "failed"
    assert cards[11]._v.cget("text") == "not-verified"
    assert cards[12]._v.cget("text") == "isolated"
    assert "CAP_NET_ADMIN" in view._network.cget("text")
    assert "firewall setup failed" in view._network.cget("text")
