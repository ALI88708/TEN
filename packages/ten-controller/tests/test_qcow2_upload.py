"""Controller upload client against a real DiskStore acting as the runtime."""
from __future__ import annotations

import json

import pytest

from tek_controller.connect import ConnectError
from tek_controller.qcow2_upload import upload_disk
from tek_runtime.disk_upload import DiskError, DiskStore


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_runtime.disk_upload.validate", lambda path: {"format": "qcow2"})
    return DiskStore(tmp_path / "runtime")


def make_transport(store, *, fail_chunks=0, corrupt=False):
    state = {"begin": 0, "chunks": 0}

    def transport(route, body, content_type, extra_headers=None):
        try:
            if route == "/tek/disk/chunk":
                state["chunks"] += 1
                if state["chunks"] <= fail_chunks:
                    raise ConnectError("TUNNEL_FAILED", "simulated dropped connection")
                data = (b"CORRUPT" + body[7:]) if corrupt else body
                return store.write_chunk(
                    extra_headers["X-TEN-Upload"],
                    int(extra_headers["X-TEN-Offset"]),
                    data,
                )
            payload = json.loads(body)
            if payload["action"] == "begin":
                state["begin"] += 1
                return store.begin(payload["name"], payload["size_bytes"], payload["sha256"])
            if payload["action"] == "complete":
                return store.complete(payload["upload_id"])
        except DiskError as exc:
            raise ConnectError(exc.code, exc.message) from None
        raise AssertionError(f"unexpected route {route}")

    return transport, state


def test_upload_transfers_every_byte(store, tmp_path):
    source = tmp_path / "disk.qcow2"
    payload = b"QFI\xfb" + bytes(range(256)) * 20
    source.write_bytes(payload)
    transport, state = make_transport(store)

    disk_id = upload_disk(b"secret", "host", "cookie", source,
                          chunk_bytes=512, transport=transport)

    assert store.path_for(disk_id).read_bytes() == payload
    assert state["begin"] == 1


def test_upload_resumes_after_a_dropped_chunk(store, tmp_path):
    source = tmp_path / "disk.qcow2"
    payload = b"z" * 3000
    source.write_bytes(payload)
    transport, state = make_transport(store, fail_chunks=1)

    disk_id = upload_disk(b"secret", "host", "cookie", source,
                          chunk_bytes=512, transport=transport)

    assert store.path_for(disk_id).read_bytes() == payload
    assert state["begin"] >= 2, "a dropped chunk must trigger a resume, not a blind retry"


def test_upload_fails_instead_of_completing_a_partial_file(store, tmp_path):
    source = tmp_path / "disk.qcow2"
    source.write_bytes(b"z" * 3000)
    transport, _ = make_transport(store, fail_chunks=10_000)

    with pytest.raises(ConnectError):
        upload_disk(b"secret", "host", "cookie", source,
                    chunk_bytes=512, retries=2, transport=transport)
    assert store.completed == {}


def test_upload_is_deduplicated_when_the_disk_is_already_there(store, tmp_path):
    source = tmp_path / "disk.qcow2"
    source.write_bytes(b"q" * 1000)
    first = upload_disk(b"secret", "host", "cookie", source,
                        chunk_bytes=512, transport=make_transport(store)[0])

    transport, state = make_transport(store)
    second = upload_disk(b"secret", "host", "cookie", source,
                         chunk_bytes=512, transport=transport)
    assert second == first
    assert state["chunks"] == 0, "an identical disk must not be uploaded twice"


def test_upload_surfaces_a_hash_mismatch(store, tmp_path):
    source = tmp_path / "disk.qcow2"
    source.write_bytes(b"z" * 1200)
    transport, _ = make_transport(store, corrupt=True)

    with pytest.raises(ConnectError) as exc:
        upload_disk(b"secret", "host", "cookie", source,
                    chunk_bytes=512, transport=transport)
    assert exc.value.code == "HASH_MISMATCH"
    assert store.completed == {}


def test_progress_reports_real_bytes(store, tmp_path):
    source = tmp_path / "disk.qcow2"
    source.write_bytes(b"z" * 1500)
    seen = []
    upload_disk(b"secret", "host", "cookie", source, chunk_bytes=512,
                progress=lambda offset, total: seen.append((offset, total)),
                transport=make_transport(store)[0])
    assert seen[-1] == (1500, 1500)
