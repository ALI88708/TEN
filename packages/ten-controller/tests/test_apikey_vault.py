"""Controller API key vault and rotation client."""
from __future__ import annotations

import os

import pytest

from tek_controller.apikey_client import rotate_api_key, rotate_if_due
from tek_controller.apikey_vault import ApiKeyVault
from tek_controller.connect import ConnectError
from tek_controller.crypto import generate_secret, secret_to_str


def make_vault(tmp_path, runtime_id="rt_aaa", host="one.example"):
    vault = ApiKeyVault(tmp_path / "apikeys.json")
    secret = generate_secret()
    vault.put(
        runtime_id, secret_b64=secret_to_str(secret), host=host,
        created_at=1000.0, expires_at=1000.0 + 7 * 24 * 3600, key_version=1,
    )
    return vault, secret


def test_key_survives_a_controller_restart(tmp_path):
    vault, secret = make_vault(tmp_path)
    reloaded = ApiKeyVault(tmp_path / "apikeys.json")
    assert reloaded.secret_for_host("one.example") == ("rt_aaa", secret)
    entry = reloaded.get("rt_aaa")
    assert entry["key_version"] == 1
    assert entry["expires_at"] == 1000.0 + 7 * 24 * 3600


def test_runtimes_never_share_keys(tmp_path):
    vault, first = make_vault(tmp_path)
    second = generate_secret()
    vault.put("rt_bbb", secret_b64=secret_to_str(second), host="two.example")
    assert vault.secret_for_host("one.example")[1] == first
    assert vault.secret_for_host("two.example")[1] == second
    assert vault.secret_for_host("unknown.example") is None
    assert set(vault.runtimes()) == {"rt_aaa", "rt_bbb"}


def test_rotation_updates_only_the_selected_runtime(tmp_path):
    vault, _ = make_vault(tmp_path)
    other = generate_secret()
    vault.put("rt_bbb", secret_b64=secret_to_str(other), host="two.example")
    new_secret = generate_secret()
    vault.record_rotation({
        "runtime_id": "rt_aaa", "secret": secret_to_str(new_secret),
        "created_at": 2000.0, "expires_at": 2000.0 + 7 * 24 * 3600,
        "key_version": 2, "status": "active",
    })
    entry = vault.get("rt_aaa")
    assert entry["key_version"] == 2
    assert entry["created_at"] == 2000.0
    assert vault.secret_for_host("one.example")[1] == new_secret
    assert vault.secret_for_host("two.example")[1] == other


def test_rotation_is_driven_by_expiry_not_by_restarts(tmp_path):
    vault, _ = make_vault(tmp_path)
    assert vault.needs_rotation("rt_aaa", now=5000.0) is False
    assert vault.needs_rotation("rt_aaa", now=1000.0 + 7 * 24 * 3600 - 3600) is True


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_vault_file_is_owner_only(tmp_path):
    vault, _ = make_vault(tmp_path)
    assert vault.permissions() == 0o600


def test_rotate_if_due_does_nothing_for_a_fresh_key():
    calls = []
    metadata = {"runtime_id": "rt_aaa", "expires_at": 1000.0 + 7 * 24 * 3600}
    result = rotate_if_due(
        b"s", "h", "c", metadata, now=5000.0,
        transport=lambda payload: calls.append(payload),
    )
    assert result is None
    assert calls == []


def test_rotate_if_due_rotates_before_expiry():
    new = generate_secret()
    metadata = {"runtime_id": "rt_aaa", "expires_at": 1000.0 + 7 * 24 * 3600}

    def transport(payload):
        assert payload == {"action": "rotate"}
        return {"runtime_id": "rt_aaa", "secret": secret_to_str(new), "key_version": 2}

    result = rotate_if_due(
        b"s", "h", "c", metadata, now=metadata["expires_at"] - 3600,
        transport=transport,
    )
    assert result["secret"] == secret_to_str(new)
    assert result["key_version"] == 2


def test_a_rotation_without_a_new_secret_is_an_error():
    with pytest.raises(ConnectError) as exc:
        rotate_api_key(b"s", "h", "c", transport=lambda payload: {"runtime_id": "rt"})
    assert exc.value.code == "ROTATE_FAILED"
