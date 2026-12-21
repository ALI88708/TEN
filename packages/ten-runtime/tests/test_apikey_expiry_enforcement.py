"""The API-key TTL is enforced at the authentication boundary.

Regression coverage for two audit findings:

* an expired (or revoked) current key must not be offered to any verifier —
  ``KeyManager.accepts`` alone is not enough if nothing calls it;
* a corrupt ``TEN_API_KEY_PREVIOUS`` line must surface as
  ``ApiKeyError("CORRUPT_KEY_STATE")``, never a bare ``ValueError``.
"""
from __future__ import annotations

import pytest

from tek_runtime.apikey import ApiKeyError, KeyManager
from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import auth_token
from tek_runtime.secret_store import FileSecretStore


def _manager(tmp_path, *, now=None, ttl_s=7 * 24 * 3600, **kwargs):
    store = FileSecretStore(tmp_path / ".env")
    options = {"ttl_s": ttl_s}
    if now is not None:
        options["now"] = now
    options.update(kwargs)
    return KeyManager(store, **options), store


def test_expired_current_key_is_rejected_by_the_auth_proxy(tmp_path):
    # ttl_s=0: the key is expired the moment it exists.
    manager, _ = _manager(tmp_path, ttl_s=0.0)
    record, _ = manager.ensure()
    proxy = AuthProxy(secret=b"x" * 32, key_manager=manager)
    assert proxy.candidate_secrets() == (), "an expired key must not authenticate"
    assert proxy.verify_auth(auth_token(record.key)) is False
    # accepts() and the proxy must agree.
    assert manager.accepts(record.key) is None


def test_revoked_key_is_rejected_by_the_auth_proxy(tmp_path):
    manager, _ = _manager(tmp_path)
    record, _ = manager.ensure()
    manager.revoke()
    proxy = AuthProxy(secret=b"x" * 32, key_manager=manager)
    assert proxy.candidate_secrets() == ()
    assert proxy.verify_auth(auth_token(record.key)) is False


def test_previous_key_inside_grace_authenticates_while_current_is_expired(tmp_path):
    # ttl_s=0: every key is expired the moment it exists (the AuthProxy
    # verifies against the wall clock). The previous key survives only through
    # its grace window — that is exactly the pairing the fix must preserve.
    manager, _ = _manager(tmp_path, ttl_s=0.0, grace_s=300.0)
    first, _ = manager.ensure()
    old = first.key
    current = manager.rotate()
    proxy = AuthProxy(secret=b"x" * 32, key_manager=manager)
    assert proxy.candidate_secrets() == (old,)
    roles = dict(proxy._accepted_roles())
    assert roles.get("previous") == old, "the surviving key keeps its role label"
    # auth_token uses the real wall clock; verification windows are ±5 min.
    assert proxy.verify_auth(auth_token(old)) is True
    assert proxy.verify_auth(auth_token(current.key)) is False
    assert manager.accepts(old) == "previous"


def test_corrupt_previous_key_line_reports_corrupt_key_state(tmp_path):
    manager, store = _manager(tmp_path)
    manager.ensure()
    manager.rotate()  # creates TEN_API_KEY_PREVIOUS
    text = store.load()
    assert "TEN_API_KEY_PREVIOUS=" in text
    corrupted = text.replace("TEN_API_KEY_PREVIOUS=", "TEN_API_KEY_PREVIOUS=not-base64!!")
    store.save(corrupted)
    with pytest.raises(ApiKeyError) as excinfo:
        KeyManager(FileSecretStore(tmp_path / ".env")).ensure()
    assert excinfo.value.code == "CORRUPT_KEY_STATE"
