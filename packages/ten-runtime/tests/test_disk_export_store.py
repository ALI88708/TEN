"""Runtime export store: bounded, resumable reads of exported QCOW2 files.

An export id is a validated file name inside the server's export directory —
never a client path — and every read is a bounded range that reports whether
more bytes remain.
"""
from __future__ import annotations

import hashlib

import pytest

from tek_runtime.disk_export import ExportStore
from tek_runtime.disk_upload import DiskError

NAME = "ten-export-op123.qcow2"
PAYLOAD = b"QFI\xfb" + bytes(range(64))


def make_export(root, name=NAME, payload=PAYLOAD):
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.write_bytes(payload)
    return path


def test_list_reports_id_name_size_and_sha256(tmp_path):
    make_export(tmp_path)
    store = ExportStore(tmp_path)

    items = store.list_exports()

    assert [item["export_id"] for item in items] == [NAME]
    assert items[0]["size_bytes"] == len(PAYLOAD)
    assert items[0]["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()


def test_sha256_is_cached_in_a_sidecar_and_not_recomputed(tmp_path, monkeypatch):
    make_export(tmp_path)
    store = ExportStore(tmp_path)
    calls = {"n": 0}
    original = __import__("tek_runtime.disk_export", fromlist=["_sha256"])._sha256

    def counted(path):
        calls["n"] += 1
        return original(path)

    monkeypatch.setattr("tek_runtime.disk_export._sha256", counted)

    store.list_exports()
    store.list_exports()

    assert calls["n"] == 1
    assert (tmp_path / f".{NAME}.sha256").is_file()


def test_read_returns_a_bounded_range_and_reports_more(tmp_path):
    make_export(tmp_path)
    store = ExportStore(tmp_path)

    first = store.read(NAME, 0, 4)

    assert first["data"] == PAYLOAD[:4]
    assert first["offset"] == 0
    assert first["next_offset"] == 4
    assert first["more"] is True
    assert first["size_bytes"] == len(PAYLOAD)

    last = store.read(NAME, len(PAYLOAD) - 2, 4096)
    assert last["data"] == PAYLOAD[-2:]
    assert last["more"] is False
    assert last["next_offset"] == len(PAYLOAD)


def test_read_rejects_out_of_range_and_out_of_bounds_lengths(tmp_path):
    make_export(tmp_path)
    store = ExportStore(tmp_path)

    with pytest.raises(DiskError) as exc:
        store.read(NAME, len(PAYLOAD) + 1, 4)
    assert exc.value.code == "BAD_RANGE"

    with pytest.raises(DiskError) as exc:
        store.read(NAME, -1, 4)
    assert exc.value.code == "BAD_RANGE"

    with pytest.raises(DiskError) as exc:
        store.read(NAME, 0, 0)
    assert exc.value.code == "BAD_RANGE"

    with pytest.raises(DiskError) as exc:
        store.read(NAME, 0, 64 * 1024**2)
    assert exc.value.code == "BAD_RANGE"


def test_export_ids_are_names_in_the_export_directory_only(tmp_path):
    make_export(tmp_path)
    outside = tmp_path.parent / "secret.qcow2"
    outside.write_bytes(b"secret")
    store = ExportStore(tmp_path)

    for bad in ("../secret.qcow2", "secret.qcow2", "/etc/passwd",
                "ten-export-../x.qcow2", "ten-export-.qcow2", ""):
        with pytest.raises(DiskError) as exc:
            store.read(bad, 0, 4)
        assert exc.value.code == "UNKNOWN_EXPORT"


def test_missing_export_is_not_found(tmp_path):
    store = ExportStore(tmp_path)
    with pytest.raises(DiskError) as exc:
        store.read(NAME, 0, 4)
    assert exc.value.code == "EXPORT_NOT_FOUND"


def test_delete_removes_the_file_and_its_hash_sidecar(tmp_path):
    make_export(tmp_path)
    store = ExportStore(tmp_path)
    store.list_exports()

    store.delete(NAME)

    assert not (tmp_path / NAME).exists()
    assert not (tmp_path / f".{NAME}.sha256").exists()
    with pytest.raises(DiskError) as exc:
        store.delete(NAME)
    assert exc.value.code == "EXPORT_NOT_FOUND"
