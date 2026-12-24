"""REAL Tk widgets (run under a display / xvfb): nothing here is mocked except the browser
launcher and, where stated, the network function being tested for UI behaviour."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "ten-runtime"))
tk = pytest.importorskip("tkinter")

import tek_controller.app as app_mod
from tek_controller.app import TekControllerApp
from tek_controller.connect import ConnectError
from tek_controller.crypto import fingerprint, generate_secret, make_cookie_value
from tek_controller.session import SessionState


@pytest.fixture
def app(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    a = TekControllerApp(root, settings_path=tmp_path / "s.json", create_delay_ms=0)
    yield a
    for w in root.winfo_children():
        if isinstance(w, tk.Toplevel):
            try: w.destroy()
            except tk.TclError: pass
    root.destroy()


def pump(app, predicate, timeout=8.0):
    """Run the real Tk mainloop until `predicate()` or timeout.

    The app's worker threads post callbacks through UiMarshaler instead of
    root.after(); the marshaler's ticker drains them while this loop runs."""
    end = time.time() + timeout

    def tick():
        if predicate() or time.time() > end:
            app.root.quit()
        else:
            app.root.after(20, tick)

    app.root.after(20, tick)
    app.root.mainloop()
    return predicate()


def _descriptor(secret):
    now, f = datetime.now(timezone.utc), "%Y-%m-%dT%H:%M:%SZ"
    return {"schema": "ten.session.v9", "protocol": "ten/9", "session_id": "s_GUITEST001",
            "created_at": now.strftime(f), "expires_at": (now + timedelta(hours=1)).strftime(f),
            "runtime_version": "0.1.0", "secret_fingerprint": fingerprint(secret),
            "display": {"transport": "vnc", "url": "https://gui-test.trycloudflare.com/vnc.html",
                        "password_scheme": "hkdf-sha256/v1", "geometry": [1280, 800]},
            "resources": {"vcpu": 2, "ram_mb": 2048, "disk_gb": 8.0},
            "guest": {"os": "Any OS", "state": "ready"}}


def _set_host(app, host="gui-test.trycloudflare.com"):
    app.connection_view.host_entry.delete(0, "end")
    app.connection_view.host_entry.insert(0, host)


# ---------------------------------------------------------------- navigation
def test_every_view_can_be_shown(app):
    for key in app.views:
        app.show_view(key); app.root.update()
        assert app.views[key].winfo_manager() == "grid"
    assert {"dashboard", "connection", "settings", "control_panel", "info"} <= set(app.views)


# ---------------------------------------------------------------- never hang
def test_unexpected_exception_in_fetch_is_shown_not_swallowed(app, monkeypatch):
    app.connection_view.set_secret(generate_secret()); _set_host(app)
    def boom(*a, **k): raise RuntimeError("kaboom")
    monkeypatch.setattr(app_mod, "fetch_descriptor", boom)
    app.fetch_and_connect()
    assert pump(app, lambda: app.connection_view.code_label.cget("text") == "INTERNAL_ERROR")
    assert "kaboom" in app.connection_view.status_label.cget("text")


def test_connect_error_is_shown(app, monkeypatch):
    app.connection_view.set_secret(generate_secret()); _set_host(app)
    def fail(*a, **k): raise ConnectError("TIMEOUT", "no answer")
    monkeypatch.setattr(app_mod, "fetch_descriptor", fail)
    app.fetch_and_connect()
    assert pump(app, lambda: app.connection_view.code_label.cget("text") == "TIMEOUT")


def test_successful_fetch_reaches_running_through_real_threads(app, monkeypatch):
    secret = generate_secret()
    app.connection_view.set_secret(secret); _set_host(app)
    monkeypatch.setattr(app_mod, "fetch_descriptor", lambda *a, **k: _descriptor(secret))
    app.fetch_and_connect()
    assert pump(app, lambda: app.session.state is SessionState.RUNNING)
    assert app.connection_view.code_label.cget("text") == "READY"


# ---------------------------------------------------------------- Info view
def test_info_view_shows_real_controller_and_storage_values(app):
    app.show_view("info")
    assert app.info_view.value("Application", "Version")
    assert app.info_view.value("Controller", "Operating System") != "Not Available"
    assert app.info_view.value("Controller", "Architecture") != "Not Available"
    assert "TEN QCOW2 FILES" in app.info_view.value("Storage", "QCOW2 Library")
    assert app.info_view.value("Runtime", "Version") == "Not connected"
    assert app.info_view.value("Virtualization", "VM Architectures") == "x86_64"
    assert app.info_view.value("Extensions", "Plugin System") == "Process-isolated, permission-gated"


def test_info_view_reports_live_runtime_capabilities(app):
    from tek_core.capabilities import ProviderCapabilities
    secret = generate_secret()
    raw = _descriptor(secret)
    raw["environment"] = ProviderCapabilities(
        "kaggle", "Kaggle",
        features={"kvm": "unavailable", "tcg": "available"},
        details={"virtualization": {"mode": "tcg"}},
    ).to_dict()
    from tek_controller.descriptor import parse_descriptor
    app.descriptor = parse_descriptor(json.dumps(raw))
    app.show_view("info")
    assert app.info_view.value("Runtime", "Provider") == "Kaggle"
    assert app.info_view.value("Virtualization", "Backend") == "tcg"
    assert app.info_view.value("Virtualization", "Acceleration") == "TCG"
    assert "tcg=available" in app.info_view.value("Runtime", "Provider Capabilities")


def test_info_view_measures_the_local_qcow2_library(app, monkeypatch, tmp_path):
    from test_qcow2_library import write_qcow2
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path)
    from tek_controller.qcow2 import storage_dir
    write_qcow2(storage_dir() / "one.qcow2")
    app.show_view("info")
    usage = app.info_view.value("Storage", "Library Usage")
    assert "1 disk(s)" in usage
    assert "MB" in usage


# ---------------------------------------------------------------- control panel
def test_control_panel_shows_real_values_and_unavailable(app):
    cp = app.control_panel_view
    cp._update({"cpu": {"percent": 12.5, "count": 4}, "ram": {"used_mb": 1000, "percent": 5.0},
                "disk": {"free_gb": 9.5, "percent": 40.0}, "gpu": None,
                "qemu": {"running": True}, "procs": [{"name": "qemu-system-x86_64", "running": True}]})
    c = cp._cards
    assert "12.5" in c[0]._v.cget("text") and c[1]._v.cget("text").startswith("4")
    assert c[6]._v.cget("text") == "Unavailable" and c[7]._v.cget("text") == "Running"
    assert "✓ qemu-system-x86_64" in cp._procs.cget("text")
    cp._update(None)
    assert c[8]._v.cget("text") == "Disconnected"


# ---------------------------------------------------------------- native viewer window
def test_open_display_launches_native_viewer_with_fresh_single_use_urls(app, monkeypatch):
    from tek_controller.viewer import ViewerLauncher
    launched = []
    monkeypatch.setattr(ViewerLauncher, "launch",
                        lambda self, url, host="", export_bridge=None:
                        launched.append((url, host, export_bridge)))
    monkeypatch.setattr(ViewerLauncher, "is_running", lambda self: False)

    app._live_host, app._live_secret = "gui-test.trycloudflare.com", generate_secret()
    app.open_display()            # Connection view button
    app.open_vnc_window()         # Dashboard button -> same native window
    urls = [u for u, _, _ in launched]
    assert len(urls) == 2 and len(set(urls)) == 2, "every window needs a NEW url"
    assert all("/tek/kickoff?ts=" in u and "&k=" in u for u in urls)
    assert all(h == "gui-test.trycloudflare.com" for _, h, _ in launched)
    # The display window gets the loopback export bridge, not the secret.
    for _, _, bridge in launched:
        assert bridge and bridge["url"].startswith("http://127.0.0.1:")
        assert bridge["token"]


def test_open_display_while_viewer_is_open_does_not_spawn_a_second_window(app, monkeypatch):
    from tek_controller.viewer import ViewerLauncher
    monkeypatch.setattr(ViewerLauncher, "is_running", lambda self: True)

    def no_relaunch(self, url, host="", **kwargs):
        raise AssertionError("must not open a second viewer window")
    monkeypatch.setattr(ViewerLauncher, "launch", no_relaunch)
    app._live_host, app._live_secret = "gui-test.trycloudflare.com", generate_secret()
    app.open_display()
    assert "already open" in app.dashboard.event_log.get("1.0", "end")


def test_open_display_without_a_session_does_not_launch_anything(app, monkeypatch):
    from tek_controller.viewer import ViewerLauncher

    def no_launch(self, url, host="", **kwargs):
        raise AssertionError("no session, no viewer")
    monkeypatch.setattr(ViewerLauncher, "launch", no_launch)
    app.open_display()


def test_closing_the_controller_closes_the_viewer_not_the_session(app, monkeypatch):
    closed = []
    monkeypatch.setattr(type(app.viewer), "close", lambda self: closed.append(1))
    monkeypatch.setattr(app.root, "destroy", lambda: None)
    before = app.session.state
    app.close()
    assert closed == [1]
    assert app.session.state is before, "closing a window must not change the VM session"


def test_copy_secret_places_secret_on_clipboard_and_host_entry_pastes_it(app):
    from tek_controller.crypto import secret_to_str
    secret = generate_secret()
    app.connection_view.set_secret(secret)
    app.connection_view._copy_secret()
    copied = app.root.clipboard_get()
    assert copied == secret_to_str(secret)

    app.root.deiconify()
    app.show_view("connection")
    app.root.update()
    app.connection_view.host_entry.focus_set()
    app.connection_view.host_entry.delete(0, "end")
    app.connection_view.host_entry.event_generate("<<Paste>>")
    app.root.update()
    assert app.connection_view.get_host() == copied
    app.root.withdraw()


def test_paste_host_button_accepts_a_full_tunnel_url(app):
    app.root.clipboard_clear()
    app.root.clipboard_append("https://managers-theorem-plc-pension.trycloudflare.com/")
    app.connection_view._paste_host()
    assert app.connection_view.get_host() == "managers-theorem-plc-pension.trycloudflare.com"


# ---------------------------------------------------------------- V9 runtime state and controls
def test_dashboard_shows_actual_environment_and_guest_allocation(app):
    from tek_core.capabilities import ProviderCapabilities
    from tek_controller.descriptor import ResourceInfo
    environment = ProviderCapabilities(
        "remote-x", "Remote X", features={"kvm": "unavailable", "tcg": "available"},
        details={"virtualization": {"mode": "tcg"}, "storage": {"persistent": False}},
    )
    app.dashboard.set_environment(environment, ResourceInfo(2, 4096, 80, 20))
    assert app.dashboard.provider_row.value.cget("text") == "Remote X"
    assert app.dashboard.virtualization_row.value.cget("text") == "tcg"
    assert "2 vCPU" in app.dashboard.guest_resources_row.value.cget("text")
    assert "20" in app.dashboard.guest_resources_row.value.cget("text")
    assert "temporary" in app.dashboard.storage_row.value.cget("text").lower()


def test_dashboard_shows_pending_allocation_while_awaiting_guest(app):
    from tek_core.capabilities import ProviderCapabilities
    from tek_controller.descriptor import ResourceInfo
    environment = ProviderCapabilities(
        "remote-x", "Remote X", features={}, details={},
    )
    app.dashboard.set_environment(environment, ResourceInfo(None, None, None))
    text = app.dashboard.guest_resources_row.value.cget("text")
    assert "not allocated" in text.lower()


def test_provision_dialog_rejects_a_disk_above_the_host_limit(app, monkeypatch):
    from tek_controller.views.provision_dialog import ProvisionDialog
    dialog = ProvisionDialog(app, max_disk_gb=8.0)
    try:
        assert "—" not in dialog._gpu.get(), "the combobox label leaked into the mode"
        dialog._guest_name.set("Test OS")
        dialog._url.set("https://example.com/os.iso")
        dialog._disk.set("9")
        calls = []
        monkeypatch.setattr(
            app, "start_guest_provisioning", lambda *a, **k: calls.append(a),
        )
        dialog._boot()
        assert calls == [], "an oversized disk must not be sent to the runtime"
        status = dialog._status.get()
        assert "at most 8" in status
    finally:
        dialog.destroy()


def test_qcow2_dialog_lists_and_selects_a_library_disk(app, monkeypatch, tmp_path):
    from test_qcow2_library import write_qcow2
    from tek_controller.views.qcow2_dialog import Qcow2Dialog
    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path)
    from tek_controller.qcow2 import storage_dir
    write_qcow2(storage_dir() / "library-disk.qcow2", virtual_size=12 * 1024**3)
    chosen = []
    dialog = Qcow2Dialog(app, on_select=chosen.append)
    try:
        assert [i.path.name for i in dialog._items] == ["library-disk.qcow2"]
        dialog._listbox.selection_set(0)
        dialog._use_selected()
    finally:
        if dialog.winfo_exists():
            dialog.destroy()
    assert chosen and chosen[0].path.name == "library-disk.qcow2"
    assert chosen[0].virtual_size_gb == 12


def test_qcow2_dialog_downloads_an_exported_disk_into_the_library(app, monkeypatch, tmp_path):
    from test_qcow2_library import qcow2_bytes
    from tek_controller.qcow2 import storage_dir
    from tek_controller.views.qcow2_dialog import Qcow2Dialog
    from tek_runtime.disk_export import ExportStore

    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path)
    exports = tmp_path / "runtime-exports"
    exports.mkdir()
    payload = qcow2_bytes() + b"\0" * 1024
    (exports / "ten-export-op9.qcow2").write_bytes(payload)
    store = ExportStore(exports)

    def transport(message):
        if message["action"] == "list":
            return {"exports": store.list_exports()}
        if message["action"] == "read":
            result = store.read(message["export_id"], message["offset"], message["length"])
            return result["data"]
        if message["action"] == "delete":
            store.delete(message["export_id"])
            return {"deleted": True}
        raise AssertionError(message)

    dialog = Qcow2Dialog(app, on_select=lambda info: None)
    monkeypatch.setattr(dialog, "_transport", lambda: transport)
    try:
        pump(app, lambda: False, timeout=0.05)
        dialog._download_from_runtime()
        assert pump(app, lambda: getattr(dialog, "_picker", None) is not None)
        picker = dialog._picker
        picker._download()
        target = storage_dir() / "ten-export-op9.qcow2"
        assert pump(app, lambda: "Saved" in picker._status.get())
        assert target.exists()
        assert target.read_bytes() == payload
        assert [item.path.name for item in dialog._items] == ["ten-export-op9.qcow2"]
    finally:
        if dialog.winfo_exists():
            dialog.destroy()


def test_qcow2_dialog_explains_when_the_runtime_has_no_exports(app, monkeypatch, tmp_path):
    from tek_controller.views.qcow2_dialog import Qcow2Dialog
    from tek_runtime.disk_export import ExportStore

    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path)
    store = ExportStore(tmp_path / "runtime-exports")
    transport = lambda message: {"exports": store.list_exports()}

    dialog = Qcow2Dialog(app, on_select=lambda info: None)
    monkeypatch.setattr(dialog, "_transport", lambda: transport)
    try:
        pump(app, lambda: False, timeout=0.05)
        dialog._download_from_runtime()
        assert pump(app, lambda: "No exported disks" in dialog._status.get())
        assert not hasattr(dialog, "_picker")
    finally:
        if dialog.winfo_exists():
            dialog.destroy()


def test_qcow2_dialog_download_requires_a_connected_runtime(app, monkeypatch, tmp_path):
    from tek_controller.views.qcow2_dialog import Qcow2Dialog

    monkeypatch.setattr("tek_controller.qcow2.documents_dir", lambda: tmp_path)
    dialog = Qcow2Dialog(app, on_select=lambda info: None)
    try:
        dialog._download_from_runtime()
        assert "Connect to a runtime" in dialog._status.get()
    finally:
        if dialog.winfo_exists():
            dialog.destroy()


def test_provision_dialog_qcow2_selection_switches_to_disk_boot(app, monkeypatch, tmp_path):
    from test_qcow2_library import write_qcow2
    from tek_controller.qcow2 import inspect_file
    from tek_controller.views.provision_dialog import ProvisionDialog
    info = inspect_file(write_qcow2(tmp_path / "boot.qcow2"), use_qemu_img=False)
    dialog = ProvisionDialog(app, max_disk_gb=8.0)
    captured = []
    try:
        dialog._on_qcow2(info)
        monkeypatch.setattr(
            app, "start_guest_provisioning",
            lambda entry, **kwargs: captured.append((entry, kwargs)),
        )
        dialog._boot()
    finally:
        dialog.destroy()
    assert captured, "Boot must reach the app with the selected disk"
    entry, kwargs = captured[0]
    assert kwargs["qcow2"] is info
    assert entry.alpine is True and entry.disk_gb == 0.0


def test_disk_provisioning_uploads_then_provisions_with_disk_id(app, monkeypatch, tmp_path):
    from test_qcow2_library import write_qcow2
    from tek_controller.descriptor import parse_descriptor
    from tek_controller.guests import GuestEntry
    from tek_controller.qcow2 import inspect_file

    secret = generate_secret()
    app._live_secret = secret
    app._live_host = "gui-test.trycloudflare.com"
    app.descriptor = parse_descriptor(json.dumps(_descriptor(secret)))
    info = inspect_file(write_qcow2(tmp_path / "d.qcow2"), use_qemu_img=False)
    entry = GuestEntry(name="Disk OS", iso_url="", alpine=True, disk_gb=0.0)
    seen = {}
    monkeypatch.setattr(
        "tek_controller.qcow2_upload.upload_disk",
        lambda *a, **k: seen.update(uploaded=True) or "d_TEST123",
    )

    class FakeProvisioner:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, payload, on_progress=None):
            seen["payload"] = payload
            return {"state": "booting"}

    monkeypatch.setattr(app_mod, "Provisioner", FakeProvisioner)
    monkeypatch.setattr(app, "_on_guest_booted", lambda: None)
    done = []
    app.start_guest_provisioning(
        entry, on_progress=lambda text: None, on_done=done.append,
        on_error=lambda exc: done.append(exc), qcow2=info,
    )
    assert pump(app, lambda: bool(done)), "the worker never finished"
    assert seen["uploaded"] is True
    payload = seen["payload"]
    assert payload["disk_id"] == "d_TEST123"
    assert "alpine" not in payload and "iso_url" not in payload
    assert payload["disk_gb"] == 0
    assert not isinstance(done[0], Exception)


def test_snapshots_dialog_lists_and_creates_via_signed_actions(app, monkeypatch):
    from tek_controller.descriptor import parse_descriptor
    from tek_controller.views.snapshots_dialog import SnapshotsDialog
    secret = generate_secret()
    app._live_secret = secret
    app._live_host = "gui-test.trycloudflare.com"
    app.descriptor = parse_descriptor(json.dumps(_descriptor(secret)))
    listing = {"active": "base", "snapshots": [{
        "name": "clean", "created_at": "2026-12-12T10:00:00",
        "file_size_bytes": 2048, "description": "fresh",
    }]}
    calls = []

    def fake_action(_secret, _host, _cookie, action, **fields):
        calls.append((action, fields))
        return listing if action == "list" else {"name": fields.get("name", "")}

    monkeypatch.setattr(
        "tek_controller.views.snapshots_dialog.snapshot_action", fake_action,
    )
    # Workers post through UiMarshaler; no mainloop priming is needed.
    dialog = SnapshotsDialog(app)
    try:
        assert pump(app, lambda: dialog._listbox.size() > 0)
        assert "clean" in dialog._listbox.get(0)
        dialog._snapshot_name.set("before-upgrade")
        dialog._description.set("checkpoint")
        dialog._create()
        assert pump(app, lambda: any(action == "create" for action, _ in calls))
        create = next(fields for action, fields in calls if action == "create")
        assert create["name"] == "before-upgrade"
        assert create["description"] == "checkpoint"
    finally:
        dialog.destroy()
    assert app.dashboard._on_snapshots == app.open_snapshots_dialog


def test_plugins_dialog_install_grant_enable_flow(app, monkeypatch, tmp_path):
    from test_plugin_manager import make_source
    from tek_controller.views.plugins_dialog import PluginsDialog
    dialog = PluginsDialog(app)
    try:
        app.plugin_manager.install(make_source(tmp_path))
        dialog._refresh()
        assert "demo" in dialog._listbox.get(0)
        dialog._listbox.selection_set(0)
        dialog._enable()
        assert "PERMISSION_REQUIRED" in dialog._status.get()
        app.plugin_manager.grant("demo", ["vm.read"])

        class FakeProcess:
            def __init__(self, *args):
                pass

            def stop(self):
                pass

            def _send(self, message):
                pass

        monkeypatch.setattr("tek_controller.plugins.manager.PluginProcess", FakeProcess)
        dialog._enable()
        assert "Enabled demo" in dialog._status.get()
        dialog._disable()
        assert "Disabled demo" in dialog._status.get()
        dialog._uninstall()
        assert "Uninstalled demo" in dialog._status.get()
    finally:
        dialog.destroy()


def test_plugin_page_renders_declarative_widgets(app):
    from tek_controller.plugins.ui_spec import PluginPage
    fired = []
    page = PluginPage(
        app.root, title="Plugin", subtitle="demo",
        widgets=[
            {"type": "label", "text": "hello"},
            {"type": "entry", "id": "name"},
            {"type": "button", "text": "Go", "action": "go"},
        ],
        on_action=lambda action, values: fired.append((action, values)),
    )
    try:
        page._entries["name"].set("abc")
        page._fire("go")
    finally:
        page.destroy()
    assert fired == [("go", {"name": "abc"})]


def test_vm_action_buttons_are_wired_to_real_operations(app, monkeypatch):
    actions = []
    monkeypatch.setattr(app.dashboard, "_on_vm_action", actions.append)
    app.dashboard.set_vm_actions_enabled(True)
    for action in ("reset", "shutdown", "export"):
        app.dashboard.vm_buttons[action].invoke()
    assert actions == ["reset", "shutdown", "export"]


def test_failed_vm_operation_is_never_reported_as_success(app, monkeypatch):
    app._live_host = "gui-test.trycloudflare.com"
    app._live_secret = generate_secret()
    app._live_session_id = "s_GUITEST001"
    monkeypatch.setattr(app_mod, "control_vm", lambda *a, **k: {
        "operation_id": "op_fail", "action": "reset", "status": "accepted", "details": {},
    })
    monkeypatch.setattr(app_mod, "fetch_control", lambda *a, **k: {
        "operation_id": "op_fail", "action": "reset", "status": "failed",
        "details": {"code": "VM_NOT_RUNNING", "message": "The guest VM is not running."},
    })
    app.vm_action("reset")
    assert pump(app, lambda: "failed" in app.dashboard.operation_label.cget("text").lower())
    log = app.dashboard.event_log.get("1.0", "end")
    assert "VM_NOT_RUNNING" in log
    assert "reset completed" not in log.lower()


def test_successful_shutdown_stops_the_vm_state_but_preserves_export_connection(app, monkeypatch):
    app._live_host = "gui-test.trycloudflare.com"
    app._live_secret = generate_secret()
    app._live_session_id = "s_GUITEST001"
    app.session.transition(SessionState.PREPARING, "test")
    app.session.transition(SessionState.CONNECTING, "test")
    app.session.transition(SessionState.RUNNING, "test")
    monkeypatch.setattr(app_mod, "control_vm", lambda *a, **k: {
        "operation_id": "op_stop", "action": "shutdown", "status": "accepted", "details": {},
    })
    monkeypatch.setattr(app_mod, "fetch_control", lambda *a, **k: {
        "operation_id": "op_stop", "action": "shutdown", "status": "completed",
        "details": {"vm_state": "stopped"},
    })
    app.vm_action("shutdown")
    assert pump(app, lambda: app.session.state is SessionState.STOPPED)
    assert app._live_host and app._live_secret, "export still needs the runtime connection"
    assert "stopped" in app.dashboard.operation_label.cget("text").lower()


def test_repeated_connection_loss_does_not_escalate_to_failed(app):
    app.session.transition(SessionState.PREPARING, "test")
    app.session.transition(SessionState.CONNECTING, "test")
    app.session.transition(SessionState.RUNNING, "test")
    app._on_fetch_error(ConnectError("TUNNEL_FAILED", "first"))
    app._on_fetch_error(ConnectError("TUNNEL_FAILED", "second"))
    assert app.session.state is SessionState.DISCONNECTED
    assert app.session.failure_reason == "second"


def test_stopped_runtime_connection_loss_is_not_a_new_vm_failure(app):
    app.session.transition(SessionState.PREPARING, "test")
    app.session.transition(SessionState.CONNECTING, "test")
    app.session.transition(SessionState.RUNNING, "test")
    app.session.transition(SessionState.STOPPING, "test")
    app.session.transition(SessionState.STOPPED, "test")
    app._on_fetch_error(ConnectError("TUNNEL_FAILED", "network lost"))
    assert app.session.state is SessionState.DISCONNECTED


def test_running_connection_loss_is_disconnected_not_failed(app):
    app.session.transition(SessionState.PREPARING, "test")
    app.session.transition(SessionState.CONNECTING, "test")
    app.session.transition(SessionState.RUNNING, "test")
    app._on_fetch_error(ConnectError("TUNNEL_FAILED", "network lost"))
    assert app.session.state is SessionState.DISCONNECTED


def test_control_panel_distinguishes_host_metrics_from_guest_allocation(app):
    cards = app.control_panel_view._cards
    assert cards[0].winfo_children()[0].cget("text") == "HOST CPU USAGE"
    assert cards[2].winfo_children()[0].cget("text") == "HOST RAM USED"
    assert cards[4].winfo_children()[0].cget("text") == "HOST DISK FREE"
    assert cards[6].winfo_children()[0].cget("text") == "HOST GPU"


def test_info_view_does_not_assume_kaggle_is_the_only_provider(app):
    texts = []
    def walk(widget):
        if isinstance(widget, (tk.Label, tk.Button, tk.Radiobutton)):
            texts.append(widget.cget("text"))
        for child in widget.winfo_children():
            walk(child)
    walk(app.info_view)
    assert not any("All computation runs on Kaggle" in text for text in texts)
    assert not any("Generate Kaggle Snippet" in text for text in texts)


def test_settings_and_runtime_cards_have_no_obsolete_not_implemented_claims(app):
    settings_text = app.settings_view.winfo_children()
    assert app.dashboard.availability_label.cget("text") != "NOT IMPLEMENTED"
    texts = []
    def walk(widget):
        texts.append(widget.cget("text") if isinstance(widget, tk.Label) else "")
        for child in widget.winfo_children():
            walk(child)
    walk(app.settings_view)
    assert not any("not implemented in this prototype" in text for text in texts)


# ---------------------------------------------------------------- terminal (REAL proxy)
def test_terminal_window_runs_a_command_through_a_real_authproxy(app, monkeypatch):
    import socket
    from tek_runtime.authproxy import AuthProxy
    from tek_controller.views.terminal_window import TerminalWindow, _WS_AVAILABLE
    if not _WS_AVAILABLE:
        pytest.skip("websocket-client not installed")
    import os
    if not os.path.exists("/bin/bash"):
        pytest.skip("terminal endpoint spawns /bin/bash (Linux/Kaggle only)")

    # Exercise the GUI/WebSocket path independently of Bubblewrap availability.
    class TestSandbox:
        def command(self):
            return ["/bin/bash", "--norc", "--noprofile", "-i"]
        def close(self):
            pass

    monkeypatch.setattr("tek_runtime.terminal_sandbox.TerminalSandbox", TestSandbox)
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret, host = generate_secret(), "gui-test.trycloudflare.com"
    proxy = AuthProxy(secret=secret); proxy.start()
    proxy.mark_ready("s_GUITEST001", "{}", host)
    try:
        cookie = make_cookie_value(secret, "s_GUITEST001", int(time.time()) + 900)   # as the app mints it
        win = TerminalWindow(app.root, tunnel_host=host, session_cookie=cookie,
                             url="ws://127.0.0.1:6080/tek/terminal")
        assert pump(app, lambda: win._st.cget("text") == "Connected")
        win._inp.insert(0, "echo TEK_GUI_$((40+2))"); win._send()
        assert pump(app, lambda: "TEK_GUI_42" in win._out.get("1.0", "end")), win._out.get("1.0", "end")
        win._close()
    finally:
        proxy.stop()


def test_terminal_with_a_bad_cookie_reports_an_error_instead_of_hanging(app):
    import socket
    from tek_runtime.authproxy import AuthProxy
    from tek_controller.views.terminal_window import TerminalWindow, _WS_AVAILABLE
    if not _WS_AVAILABLE:
        pytest.skip("websocket-client not installed")
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret, host = generate_secret(), "gui-test.trycloudflare.com"
    proxy = AuthProxy(secret=secret); proxy.start(); proxy.mark_ready("s_GUITEST001", "{}", host)
    try:
        win = TerminalWindow(app.root, tunnel_host=host, session_cookie="garbage",
                             url="ws://127.0.0.1:6080/tek/terminal")
        assert pump(app, lambda: "401" in win._out.get("1.0", "end") or "Error" in win._st.cget("text"))
        win._close()
    finally:
        proxy.stop()


def test_control_panel_polling_is_idempotent_and_thread_safe(app):
    calls = []
    cp = app.control_panel_view
    cp._on_refresh = lambda: calls.append(1) or {"cpu": {"percent": 1.0, "count": 2}, "ram": {}, "disk": {}, "gpu": None,
                                                 "qemu": {"running": True}, "procs": []}
    cp.start_polling(); cp.start_polling(); cp.start_polling()      # e.g. three reconnects
    assert pump(app, lambda: cp._cards[1]._v.cget("text").startswith("2"))
    assert len(calls) == 1, "re-starting polling must not stack refresh loops"
    cp.stop_polling()
    assert cp._job is None and cp._drain_job is None
