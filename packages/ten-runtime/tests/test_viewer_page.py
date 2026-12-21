"""Window VNC (V9): the authenticated viewer page served by the auth proxy.

The native Windows viewer window loads ``/tek/viewer`` after the kickoff
redirect. The page must authenticate with the existing session cookie,
auto-connect with the derived RFB password (no manual VNC prompt) and never
put a credential in a URL.
"""
from __future__ import annotations

import socket
import sys
import time
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))

from tek_runtime.authproxy import AuthProxy
from tek_runtime.crypto import (
    b64url_encode,
    generate_secret,
    kickoff_token_v2,
    make_cookie_value,
    vnc_password,
)
from tek_runtime.viewer import VIEWER_PATH, render_viewer_page

HOST = "viewer-test.trycloudflare.com"
SESSION = "s_VIEWER001"


@pytest.fixture
def proxy():
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 6080)) == 0:
            pytest.skip("port 6080 busy")
    secret = generate_secret()
    p = AuthProxy(secret=secret)
    p.start()
    p.mark_ready(SESSION, "{}", HOST)
    try:
        yield p, secret
    finally:
        p.stop()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _get(path: str, headers: dict | None = None):
    req = urllib.request.Request("http://127.0.0.1:6080" + path, headers=headers or {})
    try:
        with _OPENER.open(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


# ------------------------------------------------------------------ page


def test_page_embeds_derived_password_and_autoconnects():
    secret = generate_secret()
    html, headers = render_viewer_page(secret, HOST)
    assert vnc_password(secret) in html, "RFB credentials must be injected server-side"
    assert "/core/rfb.js" in html
    assert "new RFB(" in html
    assert "credentials" in html
    assert "websockify" in html
    assert "scaleViewport" in html


def test_page_never_leaks_the_session_secret():
    secret = generate_secret()
    html, _ = render_viewer_page(secret, HOST)
    assert b64url_encode(secret) not in html
    assert "tek_session=" not in html


def test_page_has_no_store_and_a_locked_down_csp():
    html, headers = render_viewer_page(generate_secret(), HOST)
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["X-Frame-Options"] == "DENY"
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src 'self'" in csp
    assert f"wss://{HOST}" in csp
    # the inline bootstrap is nonce-gated, not 'unsafe-inline'
    nonce = html.split('nonce="', 1)[1].split('"', 1)[0]
    assert f"'nonce-{nonce}'" in csp
    assert "'unsafe-inline'" not in csp


def test_page_websocket_scheme_follows_the_page_scheme():
    html, _ = render_viewer_page(generate_secret(), HOST)
    assert "location.host" in html
    assert '"wss"' in html and '"ws"' in html


def test_page_offers_export_next_to_reconnect_through_the_native_host():
    html, _ = render_viewer_page(generate_secret(), HOST)
    assert 'id="export"' in html
    assert "Export QCOW2 file" in html
    assert "pywebview" in html
    assert "start_export" in html
    assert "export_status" in html
    # Plain browsers have no pywebview host: the button must not pretend to work.
    assert "exportBtn.disabled = !host" in html or "exportBtn.disabled = true" in html
    # The button must explain the stopped-VM requirement before it is clicked.
    assert "power the guest off" in html
    assert "Closing this window does not stop the VM" in html


# ------------------------------------------------------------------ HTTP


def test_viewer_requires_a_valid_session_cookie(proxy):
    _, secret = proxy
    assert _get(VIEWER_PATH)[0] == 401
    bad = make_cookie_value(generate_secret(), SESSION, int(time.time()) + 900)
    assert _get(VIEWER_PATH, {"Cookie": f"tek_session={bad}"})[0] == 401
    other = make_cookie_value(secret, "s_OTHER", int(time.time()) + 900)
    assert _get(VIEWER_PATH, {"Cookie": f"tek_session={other}"})[0] == 401
    expired = make_cookie_value(secret, SESSION, int(time.time()) - 5)
    assert _get(VIEWER_PATH, {"Cookie": f"tek_session={expired}"})[0] == 401


def test_viewer_serves_the_page_to_an_authenticated_window(proxy):
    _, secret = proxy
    cookie = make_cookie_value(secret, SESSION, int(time.time()) + 900)
    code, headers, body = _get(VIEWER_PATH, {"Cookie": f"tek_session={cookie}"})
    assert code == 200
    assert headers["Content-Type"].startswith("text/html")
    assert headers["Cache-Control"] == "no-store"
    assert vnc_password(secret) in body


def test_kickoff_redirects_the_window_to_the_viewer(proxy):
    _, secret = proxy
    ts, nonce = int(time.time()), "windowvnc123456"
    token = kickoff_token_v2(secret, ts, nonce)
    code, headers, _ = _get(f"/tek/kickoff?ts={ts}&n={nonce}&k={token}")
    assert code == 302
    assert headers["Location"] == VIEWER_PATH
    assert "HttpOnly" in headers["Set-Cookie"]
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
