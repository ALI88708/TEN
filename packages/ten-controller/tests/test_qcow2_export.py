"""Controller download client against a real ExportStore acting as the runtime."""
from __future__ import annotations

import json

import pytest

from tek_controller.connect import ConnectError
from tek_controller.qcow2 import Qcow2Error
from tek_controller.qcow2_export import download_export, list_exports
from tek_runtime.disk_export import ExportStore
from tek_runtime.disk_upload import DiskError

from test_qcow2_library import qcow2_bytes

NAME = "ten-export-op1.qcow2"


@pytest.fixture()
def store(tmp_path):
    root = tmp_path / "exports"
    root.mkdir()
    return ExportStore(root)


def write_export(store, name=NAME, payload=None):
    data = payload if payload is not None else qcow2_bytes() + b"\0" * 4096
    (store.root / name).write_bytes(data)
    return data


def make_transport(store, *, fail_reads=0, corrupt=False):
    state = {"reads": 0, "offsets": []}

    def transport(payload):
        try:
            if payload["action"] == "list":
                return {"exports": store.list_exports()}
            if payload["action"] == "read":
                state["reads"] += 1
                if state["reads"] <= fail_reads:
                    raise ConnectError("TUNNEL_FAILED", "simulated dropped connection")
                state["offsets"].append(payload["offset"])
                result = store.read(
                    payload["export_id"], payload["offset"], payload["length"],
                )
                data = result["data"]
                if corrupt:
                    data = b"X" + data[1:]
                return data
        except DiskError as exc:
            raise ConnectError(exc.code, exc.message) from None
        raise AssertionError(f"unexpected payload {payload}")

    return transport, state


def test_download_writes_the_file_and_registers_it_in_the_library(store, tmp_path):
    data = write_export(store)
    transport, _ = make_transport(store)
    library = tmp_path / "library"
    library.mkdir()
    seen = []

    info = download_export(
        transport, NAME, library=library, chunk_bytes=1024,
        progress=lambda offset, total: seen.append((offset, total)),
    )

    assert info.path.read_bytes() == data
    assert info.path.parent == library
    assert seen[0][1] == len(data) and seen[-1][0] == len(data)
    assert [offset for offset, _ in seen] == sorted(offset for offset, _ in seen)
    record = json.loads((library / "index.json").read_text())
    assert record[NAME]["sha256"] == info_sha(store)


def info_sha(store):
    return store.list_exports()[0]["sha256"]


def test_download_resumes_from_the_local_partial_file(store, tmp_path):
    data = write_export(store)
    transport, state = make_transport(store)
    library = tmp_path / "library"
    library.mkdir()
    part = library / f".download-{NAME}.part"
    part.write_bytes(data[:7])

    info = download_export(transport, NAME, library=library, chunk_bytes=1024)

    assert info.path.read_bytes() == data
    assert state["offsets"][0] == 7
    assert not part.exists()


def test_dropped_read_resumes_instead_of_restarting(store, tmp_path):
    data = write_export(store)
    transport, state = make_transport(store, fail_reads=1)
    library = tmp_path / "library"
    library.mkdir()

    info = download_export(transport, NAME, library=library, chunk_bytes=512)

    assert info.path.read_bytes() == data
    assert state["reads"] >= 2


def test_hash_mismatch_deletes_the_partial_and_publishes_nothing(store, tmp_path):
    write_export(store)
    transport, _ = make_transport(store, corrupt=True)
    library = tmp_path / "library"
    library.mkdir()

    with pytest.raises(ConnectError) as exc:
        download_export(transport, NAME, library=library, chunk_bytes=1024)

    assert exc.value.code == "EXPORT_HASH_MISMATCH"
    assert not (library / f".download-{NAME}.part").exists()
    assert list(library.glob("*.qcow2")) == []


def test_valid_hash_but_invalid_qcow2_is_rejected(store, tmp_path):
    write_export(store, payload=b"not a qcow2 at all" * 200)
    transport, _ = make_transport(store)
    library = tmp_path / "library"
    library.mkdir()

    with pytest.raises(Qcow2Error) as exc:
        download_export(transport, NAME, library=library, chunk_bytes=1024)

    assert exc.value.code == "NOT_QCOW2"
    assert not (library / f".download-{NAME}.part").exists()
    assert list(library.glob("*.qcow2")) == []


def test_name_collision_never_overwrites_an_existing_disk(store, tmp_path):
    data = write_export(store)
    transport, _ = make_transport(store)
    library = tmp_path / "library"
    library.mkdir()
    (library / NAME).write_bytes(qcow2_bytes())

    info = download_export(transport, NAME, library=library, chunk_bytes=1024)

    assert info.path.name == "ten-export-op1-1.qcow2"
    assert info.path.read_bytes() == data


def test_unknown_export_id_is_rejected_before_any_write(store, tmp_path):
    transport, _ = make_transport(store)
    library = tmp_path / "library"
    library.mkdir()

    with pytest.raises(ConnectError) as exc:
        download_export(transport, NAME, library=library)

    assert exc.value.code == "EXPORT_NOT_FOUND"
    assert list(library.iterdir()) == []


def test_list_exports_returns_runtime_metadata(store):
    write_export(store)
    transport, _ = make_transport(store)
    assert list_exports(transport)[0]["export_id"] == NAME
