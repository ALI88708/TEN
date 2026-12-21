"""Provider capability discovery and storage honesty."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tek_runtime.secret_store import (
    BLOB_ENV,
    EnvironmentSecretStore,
    FileSecretStore,
    ProviderSecretStore,
    discover_store,
)


class FakeProviderSecrets:
    def __init__(self):
        self.values = {}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


class Adapter:
    def __init__(self, secrets=None, durable=False):
        if secrets is not None:
            self.secret_store = secrets
        self.durable_state_dir = durable


def test_provider_with_a_secret_store_is_used_first(tmp_path):
    adapter = Adapter(FakeProviderSecrets())
    store = discover_store(provider=adapter, state_dir=tmp_path)
    assert isinstance(store, ProviderSecretStore)
    caps = store.capabilities
    assert caps.secret_store and caps.persistent and caps.durable_across_sessions
    store.save("payload")
    assert store.load() == "payload"
    assert adapter.secret_store.values[BLOB_ENV] == "payload"


def test_provider_without_a_secret_store_falls_back_to_an_env_file(tmp_path):
    store = discover_store(provider=Adapter(), state_dir=tmp_path)
    assert isinstance(store, FileSecretStore)
    assert store.path == tmp_path / ".env"
    assert store.capabilities.persistent is True
    assert store.capabilities.durable_across_sessions is False, (
        "a notebook disk is not a durable store; recovery must be offered"
    )
    store.save("payload")
    assert store.load() == "payload"


def test_unwritable_state_dir_degrades_to_a_non_persistent_store(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "mkdir", refuse)
    env = {}
    store = discover_store(env=env, state_dir=tmp_path / "nope")
    assert isinstance(store, EnvironmentSecretStore)
    assert store.capabilities.persistent is False
    store.save("payload")
    assert store.load() == "payload"
    assert BLOB_ENV not in env, "the key must not leak into the process environment"


def test_file_store_replaces_atomically_and_keeps_no_temp_files(tmp_path):
    store = FileSecretStore(tmp_path / ".env")
    store.save("one")
    store.save("two")
    assert store.load() == "two"
    assert list(tmp_path.glob(".ten-key-*")) == []


def test_environment_store_slots_are_identity_isolated():
    first_mapping, second_mapping = {}, {}
    first = EnvironmentSecretStore(first_mapping)
    second = EnvironmentSecretStore(second_mapping)
    first.save("secret-a")
    assert second.load() is None, "distinct mappings must not share a slot"
    # Re-discovery with the SAME mapping finds the key again.
    again = EnvironmentSecretStore(first_mapping)
    assert again.load() == "secret-a"
    # The default (env=None) slot is process-wide.
    default_a, default_b = EnvironmentSecretStore(), EnvironmentSecretStore()
    default_a.save("default-secret")
    assert default_b.load() == "default-secret"
    assert default_a.load() == "default-secret"


@pytest.mark.skipif(os.name != "nt", reason="real Windows DPAPI test")
def test_windows_file_store_encrypts_at_rest_and_roundtrips(tmp_path):
    store = FileSecretStore(tmp_path / ".env")
    store.save("TEN_RUNTIME_ID=rt-test\nTEN_API_KEY=abc")
    raw = (tmp_path / ".env").read_text(encoding="utf-8")
    assert raw.startswith("# TEN-KEY-DPAPI:1"), "Windows contents must be DPAPI-marked"
    assert "TEN_API_KEY=abc" not in raw, "plaintext must not hit the disk"
    assert store.load() == "TEN_RUNTIME_ID=rt-test\nTEN_API_KEY=abc"
    assert store.capabilities.chmod_600 is False, "POSIX permissions are not claimed on Windows"


@pytest.mark.skipif(os.name != "nt", reason="real Windows DPAPI test")
def test_windows_file_store_reads_legacy_plaintext_and_reencrypts(tmp_path):
    path = tmp_path / ".env"
    path.write_text("legacy-plaintext-key-state", encoding="utf-8")
    store = FileSecretStore(path)
    assert store.load() == "legacy-plaintext-key-state", "legacy files stay readable"
    store.save("migrated")
    raw = path.read_text(encoding="utf-8")
    assert raw.startswith("# TEN-KEY-DPAPI:1"), "the next save must migrate to DPAPI"
    assert store.load() == "migrated"


def test_core_never_imports_a_provider_secret_sdk():
    root = Path(__file__).resolve().parent.parent / "tek_runtime"
    offenders = []
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")) and "kaggle" in stripped:
                offenders.append(f"{path.name}: {stripped}")
    assert offenders == [], "TEN Core must not depend on Kaggle APIs"
