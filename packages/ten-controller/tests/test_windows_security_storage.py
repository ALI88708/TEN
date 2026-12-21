"""REAL Windows DPAPI storage tests (not a simulation of Windows security)."""
from __future__ import annotations

import json

import pytest

from tek_controller.apikey_vault import ApiKeyVault
from tek_controller.crypto import generate_secret, secret_to_str
from tek_controller.secret_protection import SecretProtectionError

pytestmark = pytest.mark.skipif(
    not __import__("sys").platform == "win32",
    reason="real Windows DPAPI test",
)


def test_dpapi_vault_contains_no_plaintext_key_and_survives_restart(tmp_path):
    secret = generate_secret()
    encoded = secret_to_str(secret)
    path = tmp_path / "apikeys.json"
    vault = ApiKeyVault(path)
    vault.put("rt_one", secret_b64=encoded, host="one.example", key_version=1)

    raw = path.read_text(encoding="utf-8")
    assert encoded not in raw
    entry = json.loads(raw)["runtimes"]["rt_one"]
    assert entry["secret"] != encoded
    assert entry["secret_protection"] == "dpapi-currentuser"

    restarted = ApiKeyVault(path)
    assert restarted.secret_for_host("one.example") == ("rt_one", secret)
    assert list(tmp_path.glob(".ten-vault-*")) == []


def test_existing_plaintext_vault_is_migrated_to_dpapi(tmp_path):
    secret = generate_secret()
    encoded = secret_to_str(secret)
    path = tmp_path / "apikeys.json"
    path.write_text(json.dumps({
        "runtimes": {"rt_old": {"secret": encoded, "key_version": 3}},
        "hosts": {"old.example": "rt_old"},
    }), encoding="utf-8")

    vault = ApiKeyVault(path)
    assert encoded not in path.read_text(encoding="utf-8")
    assert vault.secret_for_host("old.example") == ("rt_old", secret)
    assert vault.get("rt_old")["key_version"] == 3


def test_dpapi_does_not_silently_accept_another_users_or_corrupt_blob(tmp_path):
    path = tmp_path / "apikeys.json"
    vault = ApiKeyVault(path)
    vault.put("rt_one", secret_b64=secret_to_str(generate_secret()), host="one.example")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["runtimes"]["rt_one"]["secret"] = "not-a-dpapi-blob"
    path.write_text(json.dumps(data), encoding="utf-8")

    restarted = ApiKeyVault(path)
    with pytest.raises(SecretProtectionError):
        restarted.secret_for_host("one.example")
