"""Provisioning flow: accepted != ready, failures and timeouts are surfaced."""
from __future__ import annotations

import pytest

from tek_controller.connect import ConnectError
from tek_controller.crypto import generate_secret
from tek_controller.provisioning import Provisioner, max_guest_disk_gb
from tek_core.capabilities import ProviderCapabilities


def test_host_disk_limit_mirrors_the_runtime_plan():
    env = ProviderCapabilities(
        "kaggle", "Kaggle", resources={"disk_free_bytes": 10 * 1024**3},
    )
    assert max_guest_disk_gb(env) == 8.0
    assert max_guest_disk_gb(None) is None
    assert max_guest_disk_gb(ProviderCapabilities("x", "X")) is None


def _provisioner(statuses, *, provision_result=None):
    calls = {"status": 0, "progress": []}

    def status(*args, **kwargs):
        calls["status"] += 1
        return statuses[min(calls["status"] - 1, len(statuses) - 1)]

    def provision(*args, **kwargs):
        return provision_result or {"state": "provisioning", "guest": "Alpine"}

    clock = {"now": 0.0}

    def sleep(seconds):
        clock["now"] += seconds

    provisioner = Provisioner(
        generate_secret(), "session.example", "cookie",
        provision=provision, status=status, sleep=sleep,
        monotonic=lambda: clock["now"],
    )
    return provisioner, calls


def test_polls_until_the_guest_is_booting():
    provisioner, calls = _provisioner([
        {"state": "ready", "guest_state": "awaiting_config", "awaiting_provision": True},
        {"state": "ready", "guest_state": "provisioning"},
        {"state": "ready", "guest_state": "booting"},
    ])
    status = provisioner.run({"alpine": True}, on_progress=calls["progress"].append)
    assert status["guest_state"] == "booting"
    assert calls["status"] == 3
    assert any("Accepted" in text for text in calls["progress"])


def test_ready_guest_completes_immediately_after_first_poll():
    provisioner, calls = _provisioner([{"state": "ready", "guest_state": "ready"}])
    assert provisioner.run({"alpine": True})["guest_state"] == "ready"
    assert calls["status"] == 1


def test_runtime_failure_is_not_reported_as_success():
    provisioner, calls = _provisioner([
        {"state": "failed", "guest_state": "failed",
         "failure": {"message": "ISO SHA-256 mismatch"}},
    ])
    with pytest.raises(ConnectError) as exc:
        provisioner.run({"alpine": True})
    assert exc.value.code == "PROVISION_FAILED"
    assert "SHA-256" in exc.value.message


def test_stopped_runtime_is_also_a_failure():
    provisioner, _ = _provisioner([{"state": "stopped", "guest_state": "stopped"}])
    with pytest.raises(ConnectError) as exc:
        provisioner.run({"alpine": True})
    assert exc.value.code == "PROVISION_FAILED"


def test_timeout_has_a_clear_message():
    provisioner, _ = _provisioner([
        {"state": "ready", "guest_state": "provisioning"},
    ])
    with pytest.raises(ConnectError) as exc:
        provisioner.run({"alpine": True}, timeout_s=12, poll_s=5)
    assert exc.value.code == "PROVISION_TIMEOUT"
    assert "12" in exc.value.message


def test_provision_rejection_propagates_unchanged():
    def reject(*args, **kwargs):
        raise ConnectError("ALREADY_PROVISIONED", "A guest was already accepted.")

    provisioner = Provisioner(generate_secret(), "h", "c", provision=reject)
    with pytest.raises(ConnectError) as exc:
        provisioner.run({"alpine": True})
    assert exc.value.code == "ALREADY_PROVISIONED"


def test_cookies_are_refreshed_for_long_downloads(monkeypatch):
    secret = generate_secret()
    seen = []
    clock = {"t": 1_800_000_000.0}

    def fake_time():
        clock["t"] += 5.0   # each poll happens later than the previous one
        return clock["t"]

    monkeypatch.setattr("tek_controller.provisioning.time.time", fake_time)

    def status(_secret, _host, cookie, **kwargs):
        seen.append(cookie)
        return {"state": "ready", "guest_state": "booting" if len(seen) > 1 else "provisioning"}

    provisioner = Provisioner(
        secret, "session.example", session_id="s_LONG", status=status,
        provision=lambda *a, **k: {"state": "provisioning"},
        sleep=lambda s: None,
    )
    provisioner.run({"alpine": True})
    assert len(seen) == 2
    assert seen[0] != seen[1], "a fresh cookie must be minted for every poll"
    from tek_runtime.crypto import verify_cookie_value
    for cookie in seen:
        assert verify_cookie_value(secret, "s_LONG", cookie)


def test_static_cookie_still_works_without_session_id():
    provisioner, calls = _provisioner([{"state": "ready", "guest_state": "ready"}])
    assert provisioner._cookie() == "cookie"


def test_missing_cookie_and_session_id_is_an_error():
    provisioner = Provisioner(generate_secret(), "h")
    with pytest.raises(ConnectError) as exc:
        provisioner.run({"alpine": True})
    assert exc.value.code == "NOT_READY"


def test_awaiting_flag_blocks_completion_even_in_booting_state():
    provisioner, calls = _provisioner([
        {"state": "ready", "guest_state": "booting", "awaiting_provision": True},
        {"state": "ready", "guest_state": "booting", "awaiting_provision": False},
    ])
    provisioner.run({"alpine": True})
    assert calls["status"] == 2
