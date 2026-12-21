from __future__ import annotations

import os

import pytest

import tek_runtime.disk as disk


class Result:
    def __init__(self, returncode=0, stderr="", stdout=""):
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout


def test_create_overlay_records_its_base_image(tmp_path, monkeypatch):
    base = tmp_path / "base.qcow2"
    base.write_bytes(b"base")
    commands = []

    def create_overlay(cmd, **kwargs):
        commands.append(cmd)
        with open(cmd[-2], "wb") as stream:
            stream.write(b"overlay")
        return Result()

    monkeypatch.setattr(disk.subprocess, "run", create_overlay)
    target = str(tmp_path / "overlay.qcow2")
    disk.create(disk.DiskSpec(path=target, size_gb=10, base_image=str(base)))
    command = commands[0]
    assert command[:3] == ["qemu-img", "create", "-f"]
    assert command[3:7] == ["qcow2", "-F", "qcow2", "-b"]
    assert command[7] == str(base)


def test_export_qcow2_uses_convert_and_reports_actual_file_size(tmp_path, monkeypatch):
    source = tmp_path / "source.qcow2"
    source.write_bytes(b"source")
    destination = tmp_path / "export.qcow2"
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        if cmd[1] == "convert":
            with open(cmd[-1], "wb") as stream:
                stream.write(b"exported")
        return Result()

    monkeypatch.setattr(disk.subprocess, "run", run)
    result = disk.export_qcow2(str(source), str(destination))
    assert commands[0][:4] == ["qemu-img", "convert", "-f", "qcow2"]
    assert "-c" in commands[0]
    assert result == {"path": str(destination), "format": "qcow2", "bytes": 8}


def test_export_rejects_missing_source_same_path_and_existing_destination(tmp_path):
    missing = tmp_path / "missing.qcow2"
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(missing), str(tmp_path / "out.qcow2"))
    assert exc.value.code == "DISK_NOT_FOUND"

    source = tmp_path / "source.qcow2"
    source.write_bytes(b"source")
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(source))
    assert exc.value.code == "INVALID_EXPORT_PATH"
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(source), overwrite=True)
    assert exc.value.code == "INVALID_EXPORT_PATH"

    destination = tmp_path / "existing.qcow2"
    destination.write_bytes(b"old")
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(destination))
    assert exc.value.code == "EXPORT_EXISTS"


def test_missing_qemu_img_is_a_capability_error_not_a_traceback(tmp_path, monkeypatch):
    source = tmp_path / "source.qcow2"
    source.write_bytes(b"source")
    monkeypatch.setattr(disk.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("qemu-img")))
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(tmp_path / "out.qcow2"))
    assert exc.value.code == "QEMU_IMG_UNAVAILABLE"


def test_failed_overwrite_preserves_the_existing_export(tmp_path, monkeypatch):
    source = tmp_path / "source.qcow2"
    source.write_bytes(b"source")
    destination = tmp_path / "existing.qcow2"
    destination.write_bytes(b"known-good-export")

    def fail(cmd, **kwargs):
        with open(cmd[-1], "wb") as stream:
            stream.write(b"partial-new-export")
        return Result(returncode=1, stderr="convert failed")

    monkeypatch.setattr(disk.subprocess, "run", fail)
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(destination), overwrite=True)
    assert exc.value.code == "DISK_EXPORT_FAILED"
    assert destination.read_bytes() == b"known-good-export"


def test_export_output_is_validated_before_replacing_destination(tmp_path, monkeypatch):
    source = tmp_path / "source.qcow2"
    source.write_bytes(b"source")
    destination = tmp_path / "existing.qcow2"
    destination.write_bytes(b"known-good-export")

    def run(cmd, **kwargs):
        if cmd[1] == "convert":
            with open(cmd[-1], "wb") as stream:
                stream.write(b"new-export")
            return Result()
        if cmd[1] == "check":
            return Result(returncode=2, stderr="corrupt output")
        return Result()

    monkeypatch.setattr(disk.subprocess, "run", run)
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(destination), overwrite=True)
    assert exc.value.code == "DISK_EXPORT_INVALID"
    assert destination.read_bytes() == b"known-good-export"


def test_failed_disk_overwrite_preserves_the_existing_disk(tmp_path, monkeypatch):
    target = tmp_path / "disk.qcow2"
    target.write_bytes(b"known-good-disk")

    def fail(cmd, **kwargs):
        with open(cmd[-2], "wb") as stream:
            stream.write(b"partial-new-disk")
        return Result(returncode=1, stderr="create failed")

    monkeypatch.setattr(disk.subprocess, "run", fail)
    with pytest.raises(disk.DiskError):
        disk.create(disk.DiskSpec(path=str(target), size_gb=1), overwrite=True)
    assert target.read_bytes() == b"known-good-disk"


def test_existing_disk_is_validated_before_reuse(tmp_path, monkeypatch):
    target = tmp_path / "disk.qcow2"
    target.write_bytes(b"not-a-qcow2")
    monkeypatch.setattr(
        disk, "validate",
        lambda path: (_ for _ in ()).throw(disk.DiskError("DISK_CORRUPT", "bad disk")),
    )
    with pytest.raises(disk.DiskError) as exc:
        disk.create(disk.DiskSpec(path=str(target), size_gb=1))
    assert exc.value.code == "DISK_CORRUPT"


def test_failed_export_removes_partial_output(tmp_path, monkeypatch):
    source = tmp_path / "source.qcow2"
    source.write_bytes(b"source")
    destination = tmp_path / "partial.qcow2"

    def fail(cmd, **kwargs):
        with open(cmd[-1], "wb") as stream:
            stream.write(b"partial")
        return Result(returncode=1, stderr="convert failed")

    monkeypatch.setattr(disk.subprocess, "run", fail)
    with pytest.raises(disk.DiskError) as exc:
        disk.export_qcow2(str(source), str(destination))
    assert exc.value.code == "DISK_EXPORT_FAILED"
    assert not destination.exists()
