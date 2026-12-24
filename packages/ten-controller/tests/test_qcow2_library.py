"""QCOW2 library on the Windows Controller: validation, discovery, import.

qemu-img is not installed on this machine, so the header parser is the primary
path under test; qemu-img (when present) only adds a deeper check.
"""
from __future__ import annotations

import json
import shutil
import struct

import pytest

from tek_controller.qcow2 import (
    Qcow2Error,
    import_file,
    inspect_file,
    list_library,
    storage_dir,
)

MAGIC = 0x514649FB


def qcow2_bytes(
    *,
    virtual_size: int = 10 * 1024**3,
    version: int = 3,
    backing: str | None = None,
    cluster_bits: int = 16,
) -> bytes:
    """Build a structurally valid QCOW2 header (no data clusters needed)."""
    header = bytearray(104)
    struct.pack_into(">I", header, 0, MAGIC)
    struct.pack_into(">I", header, 4, version)
    backing_bytes = backing.encode() if backing else b""
    if backing:
        struct.pack_into(">Q", header, 8, 104)      # backing_file_offset
        struct.pack_into(">I", header, 16, len(backing_bytes))
    struct.pack_into(">I", header, 20, cluster_bits)
    struct.pack_into(">Q", header, 24, virtual_size)
    struct.pack_into(">I", header, 100, 104)        # v3 header_length
    return bytes(header) + backing_bytes


def write_qcow2(path, **kwargs):
    data = qcow2_bytes(**kwargs)
    path.write_bytes(data + b"\0" * 512)
    return path


def test_inspect_reads_header_fields(tmp_path):
    path = write_qcow2(tmp_path / "disk.qcow2", virtual_size=20 * 1024**3)
    info = inspect_file(path, use_qemu_img=False)
    assert info.version == 3
    assert info.virtual_size_bytes == 20 * 1024**3
    assert info.virtual_size_gb == pytest.approx(20.0)
    assert info.file_size_bytes == path.stat().st_size
    assert info.cluster_bits == 16
    assert info.backing_file is None
    assert info.method == "header"


def test_inspect_rejects_a_non_qcow2_file(tmp_path):
    path = tmp_path / "fake.qcow2"
    path.write_bytes(b"not a disk" * 100)
    with pytest.raises(Qcow2Error) as exc:
        inspect_file(path, use_qemu_img=False)
    assert exc.value.code == "NOT_QCOW2"


def test_inspect_rejects_a_truncated_header(tmp_path):
    path = tmp_path / "short.qcow2"
    path.write_bytes(struct.pack(">I", MAGIC))
    with pytest.raises(Qcow2Error) as exc:
        inspect_file(path, use_qemu_img=False)
    assert exc.value.code == "TRUNCATED"


def test_inspect_rejects_an_unsupported_version(tmp_path):
    path = write_qcow2(tmp_path / "v1.qcow2", version=1)
    with pytest.raises(Qcow2Error) as exc:
        inspect_file(path, use_qemu_img=False)
    assert exc.value.code == "UNSUPPORTED_VERSION"


def test_inspect_rejects_a_zero_virtual_size(tmp_path):
    path = write_qcow2(tmp_path / "empty.qcow2", virtual_size=0)
    with pytest.raises(Qcow2Error) as exc:
        inspect_file(path, use_qemu_img=False)
    assert exc.value.code == "INVALID_SIZE"


def test_inspect_flags_a_backing_file_dependency(tmp_path):
    path = write_qcow2(tmp_path / "overlay.qcow2", backing="base.qcow2")
    info = inspect_file(path, use_qemu_img=False)
    assert info.backing_file == "base.qcow2"
    assert any("backing" in warning for warning in info.warnings)


def test_inspect_rejects_a_missing_file(tmp_path):
    with pytest.raises(Qcow2Error) as exc:
        inspect_file(tmp_path / "absent.qcow2", use_qemu_img=False)
    assert exc.value.code == "NOT_FOUND"


def test_storage_dir_is_created_under_documents(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path)
    path = storage_dir()
    assert path == tmp_path / "TEN QCOW2 FILES"
    assert path.is_dir()


def test_import_copies_registers_and_computes_sha256(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path / "docs")
    source = write_qcow2(tmp_path / "external.qcow2")
    info = import_file(source, use_qemu_img=False)

    destination = tmp_path / "docs" / "TEN QCOW2 FILES" / "external.qcow2"
    assert info.path == destination
    assert destination.read_bytes() == source.read_bytes()
    index = json.loads((destination.parent / "index.json").read_text())
    record = index["external.qcow2"]
    assert len(record["sha256"]) == 64
    assert record["virtual_size_bytes"] == info.virtual_size_bytes
    assert record["version"] == 3


def test_import_never_overwrites_and_picks_a_safe_name(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path / "docs")
    source = write_qcow2(tmp_path / "external.qcow2")
    first = import_file(source, use_qemu_img=False)
    second = import_file(source, use_qemu_img=False)
    assert first.path.name == "external.qcow2"
    assert second.path.name == "external-1.qcow2"
    assert first.path.read_bytes() == source.read_bytes()


def test_import_rejects_an_invalid_file(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path / "docs")
    bad = tmp_path / "bad.qcow2"
    bad.write_bytes(b"garbage")
    with pytest.raises(Qcow2Error):
        import_file(bad, use_qemu_img=False)
    assert not (tmp_path / "docs" / "TEN QCOW2 FILES").exists()


def test_import_sanitizes_the_source_name(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path / "docs")
    source = write_qcow2(tmp_path / "weird  name!.qcow2")
    info = import_file(source, use_qemu_img=False)
    assert ".." not in info.path.name
    assert info.path.parent == storage_dir()
    assert info.path.suffix == ".qcow2"


def test_list_library_returns_only_valid_files(tmp_path, monkeypatch):
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path / "docs")
    # Hermetic against a qemu-img installed on the developer's PATH: this
    # test validates the header parser, and qemu-img correctly rejects the
    # synthetic header-only image (no refcount table), which would skip it.
    real_which = shutil.which
    monkeypatch.setattr(
        "tek_controller.qcow2.shutil.which",
        lambda name: None if name == "qemu-img" else real_which(name),
    )
    library = storage_dir()
    write_qcow2(library / "good.qcow2")
    (library / "broken.qcow2").write_bytes(b"junk")
    (library / "notes.txt").write_text("ignore me")
    names = [info.path.name for info in list_library()]
    assert names == ["good.qcow2"]
