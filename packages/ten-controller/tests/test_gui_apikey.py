"""Generate API Key: confirmation, rotation, one-time reveal, vault update."""
from __future__ import annotations

import time

import pytest

tk = pytest.importorskip("tkinter")

from tek_controller.app import TekControllerApp
from tek_controller.crypto import generate_secret, secret_from_str, secret_to_str


@pytest.fixture
def app(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    controller = TekControllerApp(root, settings_path=tmp_path / "s.json", create_delay_ms=0)
    yield controller
    for window in root.winfo_children():
        if isinstance(window, tk.Toplevel):
            try:
                window.destroy()
            except tk.TclError:
                pass
    root.destroy()


def pump(app, predicate, timeout=8.0):
    """Run the real Tk mainloop until predicate().

    Workers post through UiMarshaler; its ticker drains them in this loop."""
    end = time.time() + timeout

    def tick():
        if predicate() or time.time() > end:
            app.root.quit()
        else:
            app.root.after(20, tick)

    app.root.after(20, tick)
    app.root.mainloop()
    return predicate()


def connected(app, monkeypatch):
    secret = generate_secret()
    app._live_secret = secret
    app._live_host = "one.example"
    app._live_descriptor_dict = {"api_key": {"runtime_id": "rt_aaa"}}
    monkeypatch.setattr(app, "_session_cookie_value", lambda: "cookie")
    return secret


def fake_rotation(monkeypatch):
    calls = []
    new_secret = generate_secret()

    def rotate(secret, host, cookie, **kwargs):
        calls.append((secret, host))
        return {
            "runtime_id": "rt_aaa", "secret": secret_to_str(new_secret),
            "created_at": 2000.0, "expires_at": 2000.0 + 7 * 24 * 3600,
            "key_version": 2, "status": "active",
        }

    monkeypatch.setattr("tek_controller.apikey_client.rotate_api_key", rotate)
    return calls, new_secret


def test_generate_api_key_requires_confirmation(app, monkeypatch):
    connected(app, monkeypatch)
    calls, _ = fake_rotation(monkeypatch)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: False)
    app.generate_api_key()
    assert calls == [], "cancelling must not rotate anything"


def test_generate_api_key_rotates_and_reveals_once(app, monkeypatch):
    old = connected(app, monkeypatch)
    calls, new_secret = fake_rotation(monkeypatch)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    other = generate_secret()
    app.apikey_vault.put("rt_other", secret_b64=secret_to_str(other))

    app.generate_api_key()
    assert pump(app, lambda: app.apikey_vault.get("rt_aaa") is not None)
    assert calls and calls[0][0] == old
    assert app._live_secret == new_secret
    entry = app.apikey_vault.get("rt_aaa")
    assert entry["key_version"] == 2
    assert app.apikey_vault.secret_for_host("one.example")[1] == new_secret
    app.apikey_vault.bind_host("other.example", "rt_other")
    assert app.apikey_vault.secret_for_host("other.example")[1] == other

    reveal = [w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel)]
    assert reveal, "the new key must be shown once"
    entries = reveal[0].winfo_children()
    values = [w.get() for w in entries if isinstance(w, tk.Entry)]
    assert values == [secret_to_str(new_secret)]
    log = app.dashboard.event_log.get("1.0", "end")
    assert secret_to_str(new_secret) not in log, "the key is never written to the log"


def test_generate_api_key_requires_a_connection(app, monkeypatch):
    app._live_secret = None
    app._live_host = None
    calls, _ = fake_rotation(monkeypatch)
    app.generate_api_key()
    assert calls == []


def test_boot_renewed_runtime_is_synced_not_overwritten_with_the_old_key(app, monkeypatch):
    old = generate_secret()
    new = generate_secret()
    app.apikey_vault.put(
        "rt_aaa", secret_b64=secret_to_str(old), host="one.example",
        created_at=1000.0, expires_at=1000.0 + 7 * 24 * 3600, key_version=1,
    )
    calls = []

    def sync(secret, host, cookie, **kwargs):
        calls.append(secret)
        return {
            "runtime_id": "rt_aaa", "secret": secret_to_str(new),
            "created_at": 2000.0, "expires_at": 2000.0 + 7 * 24 * 3600,
            "key_version": 2, "status": "active", "needs_rotation": False,
        }

    monkeypatch.setattr("tek_controller.apikey_client.apikey_sync", sync)
    monkeypatch.setattr(app, "_rotate_api_key", lambda *, automatic: None)
    monkeypatch.setattr(app, "_session_cookie_value", lambda: "cookie")
    app._live_secret = old
    app._live_host = "one.example"
    app._register_api_key(old, "one.example", {
        "api_key": {
            "runtime_id": "rt_aaa", "key_version": 2,
            "created_at": 2000.0, "expires_at": 2000.0 + 7 * 24 * 3600,
            "needs_rotation": False,
        },
    })
    assert pump(app, lambda: app.apikey_vault.get("rt_aaa")["key_version"] == 2)
    assert calls == [old]
    assert app.apikey_vault.secret_for_host("one.example")[1] == new
    assert app._live_secret == new


def test_connected_controller_renews_from_its_periodic_check(app, monkeypatch):
    app.apikey_vault.put(
        "rt_aaa", secret_b64=secret_to_str(generate_secret()),
        expires_at=1000.0, key_version=1,
    )
    app._live_descriptor_dict = {"api_key": {"runtime_id": "rt_aaa"}}
    calls = []
    monkeypatch.setattr(app, "_rotate_api_key", lambda *, automatic: calls.append(automatic))
    app._poll_api_key()
    assert calls == [True]


def test_concurrent_rotation_requests_are_single_flight(app, monkeypatch):
    import threading

    connected(app, monkeypatch)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def rotate(secret, host, cookie, **kwargs):
        calls.append(secret)
        started.set()
        release.wait(3)
        return {
            "runtime_id": "rt_aaa", "secret": secret_to_str(generate_secret()),
            "created_at": 2000.0, "expires_at": 2000.0 + 7 * 24 * 3600,
            "key_version": 2, "status": "active",
        }

    monkeypatch.setattr("tek_controller.apikey_client.rotate_api_key", rotate)
    app._rotate_api_key(automatic=True)
    assert started.wait(2)
    app._rotate_api_key(automatic=True)
    release.set()
    assert pump(app, lambda: not app._rotation_in_progress)
    assert len(calls) == 1
