"""Runtime disk store: signed uploads land as validated, resumable QCOW2 disks."""
from __future__ import annotations

import hashlib

import pytest

from tek_runtime.disk_upload import DiskError, DiskStore


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_begin_write_complete_produces_a_disk_id(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.disk_upload.validate", lambda path: {"format": "qcow2"})
    store = DiskStore(tmp_path)
    payload = b"QFI\xfb" + b"x" * 5000
    digest = sha(payload)

    begin = store.begin("disk.qcow2", len(payload), digest)
    upload_id = begin["upload_id"]
    assert begin["offset"] == 0

    first = store.write_chunk(upload_id, 0, payload[:2000])
    assert first["offset"] == 2000
    second = store.write_chunk(upload_id, 2000, payload[2000:])
    assert second["offset"] == len(payload)

    done = store.complete(upload_id)
    assert done["disk_id"].startswith("d_")
    assert store.path_for(done["disk_id"]).read_bytes() == payload


def test_resume_continues_from_the_server_offset(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.disk_upload.validate", lambda path: {"format": "qcow2"})
    store = DiskStore(tmp_path)
    payload = b"z" * 4096
    begin = store.begin("disk.qcow2", len(payload), sha(payload))
    store.write_chunk(begin["upload_id"], 0, payload[:1000])

    # Same name+hash resumes instead of restarting from zero.
    resumed = store.begin("disk.qcow2", len(payload), sha(payload))
    assert resumed["upload_id"] == begin["upload_id"]
    assert resumed["offset"] == 1000

    with pytest.raises(DiskError) as exc:
        store.write_chunk(begin["upload_id"], 0, payload[:10])
    assert exc.value.code == "OFFSET_MISMATCH"
    assert exc.value.details["offset"] == 1000

    store.write_chunk(begin["upload_id"], 1000, payload[1000:])
    assert store.complete(begin["upload_id"])["disk_id"]


def test_hash_mismatch_is_rejected_and_not_bootable(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.disk_upload.validate", lambda path: {"format": "qcow2"})
    store = DiskStore(tmp_path)
    payload = b"a" * 100
    begin = store.begin("disk.qcow2", len(payload), sha(b"different"))
    store.write_chunk(begin["upload_id"], 0, payload)
    with pytest.raises(DiskError) as exc:
        store.complete(begin["upload_id"])
    assert exc.value.code == "HASH_MISMATCH"
    assert store.completed == {}


def test_incomplete_upload_cannot_be_completed(tmp_path):
    store = DiskStore(tmp_path)
    payload = b"a" * 100
    begin = store.begin("disk.qcow2", len(payload), sha(payload))
    store.write_chunk(begin["upload_id"], 0, payload[:50])
    with pytest.raises(DiskError) as exc:
        store.complete(begin["upload_id"])
    assert exc.value.code == "INCOMPLETE"


def test_oversized_chunk_is_refused(tmp_path):
    store = DiskStore(tmp_path)
    payload = b"a" * 100
    begin = store.begin("disk.qcow2", len(payload), sha(payload))
    with pytest.raises(DiskError) as exc:
        store.write_chunk(begin["upload_id"], 0, payload + b"extra")
    assert exc.value.code == "SIZE_EXCEEDED"


def test_begin_rejects_bad_names_and_hashes(tmp_path):
    store = DiskStore(tmp_path)
    with pytest.raises(DiskError) as exc:
        store.begin("../evil.qcow2", 10, sha(b"x" * 10))
    assert exc.value.code == "BAD_NAME"
    with pytest.raises(DiskError) as exc:
        store.begin("ok.qcow2", 10, "not-a-hash")
    assert exc.value.code == "BAD_HASH"
    with pytest.raises(DiskError) as exc:
        store.begin("ok.qcow2", 0, sha(b""))
    assert exc.value.code == "BAD_SIZE"


def test_path_for_rejects_unknown_and_traversal_ids(tmp_path):
    store = DiskStore(tmp_path)
    with pytest.raises(DiskError) as exc:
        store.path_for("d_unknown")
    assert exc.value.code == "UNKNOWN_DISK"
    with pytest.raises(DiskError):
        store.path_for("../../etc/passwd")


def test_completed_disk_is_deduplicated_by_hash(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.disk_upload.validate", lambda path: {"format": "qcow2"})
    store = DiskStore(tmp_path)
    payload = b"q" * 64
    digest = sha(payload)
    begin = store.begin("disk.qcow2", len(payload), digest)
    store.write_chunk(begin["upload_id"], 0, payload)
    done = store.complete(begin["upload_id"])

    again = store.begin("disk.qcow2", len(payload), digest)
    assert again.get("status") == "complete"
    assert again["disk_id"] == done["disk_id"]


def test_insufficient_free_space_is_reported(tmp_path, monkeypatch):
    class Usage:
        free = 10

    monkeypatch.setattr("tek_runtime.disk_upload.shutil.disk_usage", lambda path: Usage())
    store = DiskStore(tmp_path)
    with pytest.raises(DiskError) as exc:
        store.begin("big.qcow2", 100, sha(b"x" * 100))
    assert exc.value.code == "NO_SPACE"


def test_invalid_qcow2_is_rejected_on_completion(tmp_path, monkeypatch):
    def fail(path):
        raise DiskError("NOT_QCOW2", "not a disk")

    monkeypatch.setattr("tek_runtime.disk_upload.validate", fail)
    store = DiskStore(tmp_path)
    payload = b"junk" * 10
    begin = store.begin("disk.qcow2", len(payload), sha(payload))
    store.write_chunk(begin["upload_id"], 0, payload)
    with pytest.raises(DiskError) as exc:
        store.complete(begin["upload_id"])
    assert exc.value.code == "NOT_QCOW2"
    assert store.completed == {}
