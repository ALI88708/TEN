from __future__ import annotations

import pytest

from tek_controller.viewer_host import validate_viewer_url


@pytest.mark.parametrize("url", [
    "https://session.example/tek/kickoff?ts=1&n=abc&k=token",
    "http://127.0.0.1:6080/tek/kickoff?ts=1&n=abc&k=token",
    "http://localhost:6080/tek/kickoff?ts=1&n=abc&k=token",
])
def test_viewer_accepts_https_and_exact_loopback_http(url):
    assert validate_viewer_url(url) == url


@pytest.mark.parametrize("url", [
    "http://session.example/tek/kickoff",
    "http://127.0.0.1.evil.example/tek/kickoff",
    "http://localhost.evil.example/tek/kickoff",
    "http://user:password@127.0.0.1:6080/tek/kickoff",
    "https://user:password@session.example/tek/kickoff",
    "file:///tmp/viewer.html",
    "",
])
def test_viewer_rejects_unsafe_or_credential_bearing_urls(url):
    with pytest.raises(ValueError):
        validate_viewer_url(url)


def test_viewer_host_uses_the_platform_backend(monkeypatch):
    import io
    import tek_controller.viewer_host as host

    class Capabilities:
        def viewer_capabilities(self):
            return {"available": True, "backend": "gtk", "dependency": "WebKitGTK"}

    class FakeWebview:
        settings = {}
        gui = None

        @classmethod
        def create_window(cls, *args, **kwargs):
            return None

        @classmethod
        def start(cls, gui, **kwargs):
            cls.gui = gui

    monkeypatch.setattr("tek_core.platform.default_platform", lambda: Capabilities())
    monkeypatch.setitem(__import__("sys").modules, "webview", FakeWebview)
    monkeypatch.setattr("sys.stdin", io.StringIO("https://session.example/tek/kickoff?ts=1&n=abc&k=token\n"))
    assert host.main() == 0
    assert FakeWebview.gui == "gtk"


def test_viewer_host_reports_missing_platform_backend(monkeypatch):
    import io
    import tek_controller.viewer_host as host

    class Capabilities:
        def viewer_capabilities(self):
            return {"available": False, "reason": "WebKitGTK is missing"}

    monkeypatch.setattr("tek_core.platform.default_platform", lambda: Capabilities())
    monkeypatch.setattr("sys.stdin", io.StringIO("https://session.example/tek/kickoff?ts=1&n=abc&k=token\n"))
    assert host.main() == 3
