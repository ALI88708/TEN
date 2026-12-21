"""Cross-platform native display policy; real Tk controller, no browser fallback."""
from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")

from tek_controller.app import TekControllerApp
from tek_controller.crypto import generate_secret
from tek_controller.viewer import ViewerLauncher


@pytest.fixture
def app(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    controller = TekControllerApp(root, settings_path=tmp_path / "s.json", create_delay_ms=0)
    yield controller
    root.destroy()


def test_unsupported_native_display_never_opens_a_browser_or_fake_window(app, monkeypatch):
    class Capabilities:
        def viewer_capabilities(self):
            return {"available": False, "reason": "WebKitGTK is missing"}

    monkeypatch.setattr("tek_core.platform.default_platform", lambda: Capabilities())
    monkeypatch.setattr(
        ViewerLauncher, "launch",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not launch")),
    )
    app._live_host, app._live_secret = "host.example", generate_secret()
    app.open_display()
    assert app.connection_view.code_label.cget("text") == "VIEWER_UNSUPPORTED"
    assert not hasattr(app, "webbrowser")
