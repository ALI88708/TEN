"""API key lifecycle: generation, persistence, rotation, verification."""
from __future__ import annotations

import os
import threading

import pytest

from tek_runtime.apikey import (
    KEY_BYTES,
    ApiKeyError,
    KeyManager,
    decode_key,
    encode_key,
    generate_api_key,
    new_runtime_id,
    verifier_for,
)
from tek_runtime.secret_store import FileSecretStore


def clock(start=1_700_000_000.0):
    state = {"t": start}
    return state, lambda: state["t"]


def manager(tmp_path, state=None, **kwargs):
    state = state or clock()[0]
    store = FileSecretStore(tmp_path / ".env")
    kwargs.setdefault("now", lambda: state["t"])
    return KeyManager(store, **kwargs), store, state


# -- generation ---------------------------------------------------------

def test_generated_keys_are_256_bit_base64url_and_unique():
    a, b = generate_api_key(), generate_api_key()
    assert len(a) == KEY_BYTES == 32
    assert a != b
    text = encode_key(a)
    assert text.isascii()
    assert decode_key(text) == a
    assert "+" not in text and "/" not in text


def test_each_runtime_gets_its_own_key_and_verifier(tmp_path):
    first, _, _ = manager(tmp_path / "one")
    second, _, _ = manager(tmp_path / "two")
    a, _ = first.ensure()
    b, _ = second.ensure()
    assert a.runtime_id != b.runtime_id
    assert a.key != b.key
    assert verifier_for(a.runtime_id, a.key) != verifier_for(b.runtime_id, a.key)
    assert first.accepts(b.key) is None, "another runtime's key must be rejected"


def test_decode_rejects_wrong_length_and_non_ascii():
    with pytest.raises(ValueError):
        decode_key("short")
    with pytest.raises(ValueError):
        decode_key("مفتاح")


# -- persistence --------------------------------------------------------

def test_key_survives_a_runtime_restart_without_being_regenerated(tmp_path):
    state, _ = clock()
    first, _, _ = manager(tmp_path, state)
    record, created = first.ensure()
    assert created is True
    second, _, _ = manager(tmp_path, state)
    reloaded, created = second.ensure()
    assert created is False
    assert reloaded.key == record.key
    assert reloaded.runtime_id == record.runtime_id
    assert reloaded.key_version == record.key_version


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_env_file_is_owner_only(tmp_path):
    first, store, _ = manager(tmp_path)
    first.ensure()
    assert store.permissions() == 0o600


def test_corrupt_state_is_reported_not_silently_replaced(tmp_path):
    first, store, _ = manager(tmp_path)
    first.ensure()
    store.path.write_text("TEN_RUNTIME_ID=broken\n", encoding="utf-8")
    second, _, _ = manager(tmp_path)
    with pytest.raises(ApiKeyError) as exc:
        second.ensure()
    assert exc.value.code == "CORRUPT_KEY_STATE"


def test_env_file_does_not_leak_the_key_into_logs(tmp_path, capsys):
    first, _, _ = manager(tmp_path)
    record, _ = first.ensure()
    first.rotate()
    printed = capsys.readouterr().out
    assert encode_key(record.key) not in printed
    assert encode_key(first.record.key) not in printed


# -- rotation -----------------------------------------------------------

def test_rotation_changes_key_and_keeps_a_bounded_grace(tmp_path):
    state, _ = clock()
    first, _, _ = manager(tmp_path, state)
    record, _ = first.ensure()
    old = record.key
    rotated = first.rotate()
    assert rotated.key != old
    assert rotated.key_version == record.key_version + 1
    assert rotated.runtime_id == record.runtime_id
    assert rotated.expires_at == pytest.approx(state["t"] + 7 * 24 * 3600)
    assert first.accepts(rotated.key) == "current"
    assert first.accepts(old) == "previous"
    state["t"] += 301  # beyond the 5-minute live grace
    assert first.accepts(old) is None
    first.sweep()
    assert first.record.previous_key is None


def test_expired_and_revoked_keys_are_rejected(tmp_path):
    state, _ = clock()
    first, _, _ = manager(tmp_path, state)
    record, _ = first.ensure()
    state["t"] = record.expires_at + 1
    assert first.accepts(record.key) is None
    state["t"] = record.created_at
    first.revoke()
    assert first.accepts(record.key) is None


def test_boot_renewal_rotates_near_expiry_and_allows_reconnect(tmp_path):
    state, _ = clock()
    first, _, _ = manager(tmp_path, state)
    record, _ = first.ensure()
    old = record.key
    state["t"] = record.expires_at - 3600  # inside the 48 h renewal margin
    second, _, _ = manager(tmp_path, state)
    renewed, created = second.ensure()
    assert created is False
    assert renewed.key != old, "a due key must be renewed on boot"
    assert renewed.runtime_id == record.runtime_id
    assert second.accepts(old) == "previous", "startup grace allows reconnect"
    state["t"] += 3601
    assert second.accepts(old) is None, "startup grace is bounded, not forever"


def test_a_failed_rotation_keeps_the_old_key(tmp_path):
    first, store, _ = manager(tmp_path)
    record, _ = first.ensure()
    original = store.save

    def failing(_text):
        raise OSError("disk full")

    store.save = failing
    with pytest.raises(OSError):
        first.rotate()
    assert first.record.key == record.key
    assert first.accepts(record.key) == "current"
    store.save = original


def test_concurrent_rotations_coalesce_instead_of_rotating_twice(tmp_path):
    first, store, _ = manager(tmp_path)
    record, _ = first.ensure()
    original_save = store.save
    entered = threading.Event()
    release = threading.Event()
    writes = []

    def blocking_save(text):
        writes.append(text)
        entered.set()
        release.wait(3)
        original_save(text)

    store.save = blocking_save
    results = []

    def rotate():
        results.append(first.rotate().key_version)

    workers = [threading.Thread(target=rotate) for _ in range(2)]
    workers[0].start()
    assert entered.wait(2)
    workers[1].start()
    release.set()
    for worker in workers:
        worker.join()
    assert results == [record.key_version + 1, record.key_version + 1]
    assert len(writes) == 1, "the second caller must reuse the completed rotation"

    # Sequential, intentional rotations still advance the version normally.
    store.save = original_save
    assert first.rotate().key_version == record.key_version + 2


def test_rotation_rejects_reusing_the_same_key(tmp_path):
    first, _, _ = manager(tmp_path)
    record, _ = first.ensure()
    with pytest.raises(ApiKeyError) as exc:
        first.rotate(new_key=record.key)
    assert exc.value.code == "KEY_REUSED"


def test_metadata_never_contains_key_material(tmp_path):
    first, _, _ = manager(tmp_path)
    record, _ = first.ensure()
    meta = first.metadata()
    assert "key" not in meta and "previous_key" not in meta
    assert encode_key(record.key) not in str(meta)
    assert meta["runtime_id"] == record.runtime_id
    assert meta["storage"]["kind"] == "file"


def test_runtime_id_format(tmp_path):
    assert new_runtime_id().startswith("rt_")
    assert len(new_runtime_id()) == 19


def test_grace_and_previous_key_survive_a_runtime_restart(tmp_path):
    state, _ = clock()
    first, store, _ = manager(tmp_path, state)
    record, _ = first.ensure()
    old = record.key
    rotated = first.rotate()
    state["t"] += 30

    second, _, _ = manager(tmp_path, state)
    reloaded, created = second.ensure()
    assert created is False
    assert reloaded.key == rotated.key
    assert second.accepts(old) == "previous"
    state["t"] += 301
    third, _, _ = manager(tmp_path, state)
    third.ensure()
    assert third.accepts(old) is None


def test_verifier_matching_is_bound_to_runtime_and_constant_time(tmp_path):
    from tek_runtime.apikey import verifier_matches

    first, _, _ = manager(tmp_path / "one")
    record, _ = first.ensure()
    expected = verifier_for(record.runtime_id, record.key)
    assert verifier_matches(record.runtime_id, record.key, expected) is True
    assert verifier_matches("rt_other", record.key, expected) is False
    assert verifier_matches(record.runtime_id, generate_api_key(), expected) is False
