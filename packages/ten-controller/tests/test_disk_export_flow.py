"""Export then download: one action from the guest display window."""
from __future__ import annotations

import pytest

from tek_controller.connect import ConnectError
from tek_controller.disk_export_flow import export_and_download


class FakeInfo:
    def __init__(self, name="ten-export-op1.qcow2"):
        self.path = type("P", (), {"name": name, "parent": "library"})()


def make_flow(*, statuses=None, path="/data/ten-export-op1.qcow2",
              listed=True, download_error=None, fail_details=None):
    calls = {"control": [], "status": 0, "download": []}
    statuses = list(statuses or ["completed"])

    def control(secret, host, cookie, action, **kwargs):
        calls["control"].append((action, kwargs))
        return {"status": "accepted"}

    def status(secret, host, cookie, **kwargs):
        calls["status"] += 1
        if fail_details is not None:
            return {"status": "failed", "details": fail_details}
        state = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        if state == "completed":
            return {"status": "completed", "details": {"path": path}}
        return {"status": state, "details": {}}

    def list_fn(transport):
        return ([{"export_id": "ten-export-op1.qcow2", "size_bytes": 10,
                  "sha256": "0" * 64}] if listed else [])

    def download(transport, export_id, *, progress, **kwargs):
        calls["download"].append(export_id)
        if download_error:
            raise download_error
        if progress:
            progress(10, 10)
        return FakeInfo(export_id)

    return calls, control, status, list_fn, download


def test_export_then_downloads_the_new_export():
    calls, control, status, list_fn, download = make_flow(statuses=["running", "completed"])
    seen = []

    info = export_and_download(
        b"secret", "host", "cookie", scheme="https",
        control=control, status=status, list_fn=list_fn, download=download,
        transport=object(), sleep=lambda _s: None,
        progress=lambda message, percent: seen.append((message, percent)),
    )

    assert [action for action, _ in calls["control"]] == ["export"]
    assert calls["status"] >= 2, "the flow must poll the real operation status"
    assert calls["download"] == ["ten-export-op1.qcow2"]
    assert info.path.name == "ten-export-op1.qcow2"
    messages = [message for message, _ in seen]
    assert any("Export" in message for message in messages)
    assert any("Download" in message for message in messages)


def test_failed_export_surfaces_the_runtime_code_and_downloads_nothing():
    calls, control, status, list_fn, download = make_flow(
        fail_details={"code": "VM_MUST_BE_STOPPED", "message": "Shut the guest down first."},
    )
    with pytest.raises(ConnectError) as exc:
        export_and_download(
            b"secret", "host", "cookie",
            control=control, status=status, list_fn=list_fn, download=download,
            transport=object(), sleep=lambda _s: None,
        )
    assert exc.value.code == "VM_MUST_BE_STOPPED"
    assert calls["download"] == []


def test_export_that_the_runtime_did_not_list_is_not_downloaded():
    calls, control, status, list_fn, download = make_flow(listed=False)
    with pytest.raises(ConnectError) as exc:
        export_and_download(
            b"secret", "host", "cookie",
            control=control, status=status, list_fn=list_fn, download=download,
            transport=object(), sleep=lambda _s: None,
        )
    assert exc.value.code == "EXPORT_NOT_FOUND"
    assert calls["download"] == []
