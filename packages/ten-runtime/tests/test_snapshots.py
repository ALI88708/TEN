"""Disk snapshots: QCOW2 overlays, dependency safety, no pretend RAM state."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tek_runtime.snapshots import SnapshotError, SnapshotManager


class FakeQemuImg:
    def __init__(self):
        self.calls = []
        self.fail_check = False
        self.fail_create = False

    def __call__(self, args):
        self.calls.append(args)
        if args[0] == "create":
            if self.fail_create:
                return subprocess.CompletedProcess(args, 1, "", "simulated create failure")
            Path(args[-1]).write_bytes(b"overlay")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "check":
            return subprocess.CompletedProcess(
                args, 1 if self.fail_check else 0, "", "corrupt" if self.fail_check else "",
            )
        if args[0] == "commit":
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "info":
            return subprocess.CompletedProcess(args, 0, '{"virtual-size": 1073741824}', "")
        raise AssertionError(args)


@pytest.fixture()
def base(tmp_path):
    disk = tmp_path / "disk.qcow2"
    disk.write_bytes(b"base-disk")
    return disk


def manager(base, **kwargs):
    runner = kwargs.pop("runner", FakeQemuImg())
    return SnapshotManager(base, runner=runner, **kwargs), runner


def test_create_records_metadata_and_overlay(base):
    mgr, runner = manager(base)
    entry = mgr.create("clean", description="fresh install")
    assert entry["name"] == "clean"
    assert entry["description"] == "fresh install"
    assert entry["kind"] == "disk", "disk-only snapshots must never claim RAM state"
    assert Path(entry["overlay"]).exists()
    assert mgr.list()["active"] == "base"
    assert runner.calls[0][:2] == ["create", "-f"]


def test_create_is_rejected_while_the_vm_is_running(base):
    mgr, _ = manager(base, is_running=lambda: True)
    with pytest.raises(SnapshotError) as exc:
        mgr.create("clean")
    assert exc.value.code == "SNAPSHOT_VM_RUNNING"


def test_invalid_and_duplicate_names_are_rejected(base):
    mgr, _ = manager(base)
    with pytest.raises(SnapshotError) as exc:
        mgr.create("../escape")
    assert exc.value.code == "SNAPSHOT_BAD_NAME"
    mgr.create("clean")
    with pytest.raises(SnapshotError) as exc:
        mgr.create("clean")
    assert exc.value.code == "SNAPSHOT_EXISTS"


def test_failed_create_does_not_register_a_snapshot(base):
    runner = FakeQemuImg()
    runner.fail_create = True
    mgr, _ = manager(base, runner=runner)
    with pytest.raises(SnapshotError) as exc:
        mgr.create("broken")
    assert exc.value.code == "SNAPSHOT_FAILED"
    assert mgr.list()["snapshots"] == []


def test_restore_switches_the_active_disk_and_back(base):
    mgr, _ = manager(base)
    mgr.create("clean")
    entry = mgr.restore("clean")
    assert mgr.list()["active"] == "clean"
    assert mgr.active_disk_path().endswith("clean.qcow2")
    mgr.restore("base")
    assert mgr.list()["active"] == "base"
    assert mgr.active_disk_path() == str(base)
    assert entry["name"] == "clean"


def test_restore_requires_an_existing_snapshot(base):
    mgr, _ = manager(base)
    with pytest.raises(SnapshotError) as exc:
        mgr.restore("missing")
    assert exc.value.code == "SNAPSHOT_NOT_FOUND"


def test_delete_active_snapshot_is_refused_until_base_is_restored(base):
    mgr, _ = manager(base)
    mgr.create("clean")
    mgr.restore("clean")
    with pytest.raises(SnapshotError) as exc:
        mgr.delete("clean")
    assert exc.value.code == "SNAPSHOT_ACTIVE"
    mgr.restore("base")
    mgr.delete("clean")
    assert mgr.list()["snapshots"] == []
    assert not (base.parent / "disk.snapshots" / "clean.qcow2").exists()


def test_delete_unknown_snapshot(base):
    mgr, _ = manager(base)
    with pytest.raises(SnapshotError) as exc:
        mgr.delete("missing")
    assert exc.value.code == "SNAPSHOT_NOT_FOUND"


def test_commit_is_blocked_by_other_dependents(base):
    mgr, _ = manager(base)
    mgr.create("one")
    mgr.create("two")
    with pytest.raises(SnapshotError) as exc:
        mgr.commit("one")
    assert exc.value.code == "SNAPSHOT_DEPENDENTS"


def test_commit_merges_a_single_overlay_into_the_base(base):
    mgr, runner = manager(base)
    mgr.create("only")
    mgr.commit("only")
    assert mgr.list()["snapshots"] == []
    assert mgr.list()["active"] == "base"
    assert any(call[0] == "commit" for call in runner.calls)


def test_verify_reports_corruption(base):
    runner = FakeQemuImg()
    runner.fail_check = True
    mgr, _ = manager(base, runner=runner)
    mgr.create("clean")
    with pytest.raises(SnapshotError) as exc:
        mgr.verify("clean")
    assert exc.value.code == "SNAPSHOT_CORRUPT"


def test_metadata_survives_a_new_manager_instance(base):
    mgr, _ = manager(base)
    mgr.create("clean", description="kept")
    mgr.restore("clean")
    again, _ = manager(base)
    listing = again.list()
    assert listing["active"] == "clean"
    assert listing["snapshots"][0]["description"] == "kept"
