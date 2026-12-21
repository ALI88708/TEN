"""Runtime entry point: one-time key reveal, legacy path, descriptor hygiene."""
from __future__ import annotations

import json

from tek_runtime.apikey import KeyManager, encode_key, generate_api_key
from tek_runtime.control import make_descriptor
from tek_runtime.crypto import generate_secret
from tek_runtime.main import main
from tek_runtime.secret_store import FileSecretStore


class FakeSession:
    captured: dict = {}

    def __init__(self, **kwargs):
        FakeSession.captured = kwargs

    def start(self):
        return None

    def wait(self):
        return None


def run_main(monkeypatch, store, capsys):
    monkeypatch.setattr("tek_runtime.session.TekSession", FakeSession)
    main(key_store=store)
    return capsys.readouterr().out


def test_new_key_is_revealed_exactly_once(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("TEN_SESSION_SECRET", raising=False)
    monkeypatch.delenv("TEK_SESSION_SECRET", raising=False)
    store = FileSecretStore(tmp_path / ".env")
    first = run_main(monkeypatch, store, capsys)
    key = FakeSession.captured["secret"]
    assert "NEW TEN API KEY" in first
    assert encode_key(key) in first, "the one-time reveal must show the key"
    assert FakeSession.captured["key_manager"] is not None

    second = run_main(monkeypatch, store, capsys)
    assert encode_key(key) not in second, "re-running must not reveal the key again"
    assert "NEW TEN API KEY" not in second
    assert FakeSession.captured["secret"] == key, "the same key is reused"


def test_external_secret_keeps_the_legacy_path(monkeypatch, tmp_path, capsys):
    secret = generate_secret()
    monkeypatch.setenv("TEN_SESSION_SECRET", encode_key(secret))
    monkeypatch.delenv("TEK_SESSION_SECRET", raising=False)
    output = run_main(monkeypatch, FileSecretStore(tmp_path / ".env"), capsys)
    assert FakeSession.captured["secret"] == secret
    assert FakeSession.captured["key_manager"] is None
    assert "NEW TEN API KEY" not in output


def test_non_persistent_storage_warns_instead_of_silent_rekey(monkeypatch, capsys):
    from tek_runtime.secret_store import EnvironmentSecretStore

    monkeypatch.delenv("TEN_SESSION_SECRET", raising=False)
    monkeypatch.delenv("TEK_SESSION_SECRET", raising=False)
    output = run_main(monkeypatch, EnvironmentSecretStore({}), capsys)
    assert "no persistent secret storage" in output


def test_descriptor_carries_metadata_but_never_the_key(tmp_path):
    manager = KeyManager(FileSecretStore(tmp_path / ".env"))
    record, _ = manager.ensure()
    secret = generate_api_key()
    _, raw = make_descriptor(
        secret, "https://host.example", {"vcpu": 1}, api_key=manager.metadata(),
    )
    descriptor = json.loads(raw)
    assert descriptor["api_key"]["runtime_id"] == record.runtime_id
    assert "expires_at" in descriptor["api_key"]
    assert encode_key(record.key) not in raw
    assert encode_key(secret) not in raw
    assert "secret" not in descriptor["api_key"]


def test_key_files_are_git_ignored():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    ignore = (root / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in ignore
    assert "apikeys.json" in ignore
    assert ".ten/" in ignore
