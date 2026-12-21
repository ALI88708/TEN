"""Window VNC — the authenticated viewer page for the native Windows window.

The controller opens a dedicated window whose only navigation is the single-use
kickoff URL. The kickoff endpoint sets the session cookie and redirects here.
This page is the *only* place the derived RFB password is rendered, and it is
gated by the same session cookie that gates the WebSocket:

  * no manual VNC password prompt — credentials are passed to noVNC's RFB client;
  * no credential in any URL — the password lives in this authenticated,
    ``no-store`` response body only;
  * the page talks to ``<scheme>://<host>/websockify`` on its own origin, so the
    existing cookie + Origin checks on the WebSocket upgrade keep working;
  * QEMU's RFB server, websockify and the tunnel are untouched.

noVNC >= 1.0 exposes ``core/rfb.js`` as an ES module whose default export is
constructable with ``new RFB(target, url, {credentials: ...})``.
"""
from __future__ import annotations

import json
import secrets

from .crypto import vnc_password

VIEWER_PATH = "/tek/viewer"

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TEN - Guest VM Display</title>
<style nonce="__NONCE__">
  :root { color-scheme: dark; }
  html, body { margin:0; height:100%; background:#0A0A0B; color:#F5F5F7;
               overflow:hidden; font-family:"Segoe UI",system-ui,sans-serif; }
  #app { position:relative; display:flex; flex-direction:column; height:100%; }
  #bar { display:flex; align-items:center; gap:8px; height:38px; padding:0 12px;
         flex:none; background:#0E0E10; border-bottom:1px solid #232329; }
  #bar .title { font:600 11px/1 Consolas,monospace; letter-spacing:.08em; color:#9C9CA6; }
  #status { margin-left:auto; font-size:12px; color:#9C9CA6; }
  button { background:#17171B; color:#F5F5F7; border:1px solid #3A3A44;
           border-radius:3px; padding:5px 10px; font-size:12px; cursor:pointer; }
  button:hover { background:#202026; }
  #screen { flex:1; min-height:0; background:#0C0C0E; }
  #screen canvas { display:block; }
  #overlay { position:absolute; inset:39px 0 0 0; display:none; align-items:center;
             justify-content:center; flex-direction:column; gap:14px; padding:24px;
             text-align:center; background:#0A0A0B; color:#9C9CA6; }
  #overlay.visible { display:flex; }
  #overlay .hint { max-width:430px; font-size:12px; line-height:1.5; color:#7C7C88; }
  #overlay .hint code { color:#9C9CA6; }
</style>
</head>
<body>
<div id="app">
  <div id="bar">
    <span class="title">GUEST VM - VNC DISPLAY</span>
    <button id="cad" type="button">Ctrl+Alt+Del</button>
    <button id="full" type="button">Fullscreen</button>
    <button id="export" type="button" title="Power the guest off first (Controller &gt; Shutdown), then export the disk to your PC.">Export QCOW2 file</button>
    <span id="status">Connecting...</span>
  </div>
  <div id="screen"></div>
  <div id="overlay">
    <div id="message"></div>
    <button id="reconnect" type="button">Reconnect</button>
    <button id="export-overlay" type="button" title="Power the guest off first (Controller &gt; Shutdown), then export the disk to your PC.">Export QCOW2 file</button>
    <div class="hint">To save this VM's disk on your PC: power the guest off
      (Controller &gt; Shutdown, or <code>poweroff</code> inside the guest), wait a
      few seconds, then press Export QCOW2 file. Closing this window does not stop the VM.</div>
  </div>
</div>
<script nonce="__NONCE__">
  // Recovery/window controls do not depend on noVNC. They must still work when
  // /core/rfb.js cannot be loaded, which is exactly when Reconnect is needed.
  const statusEl = document.getElementById("status");
  const overlay = document.getElementById("overlay");
  const message = document.getElementById("message");
  const reconnectBtn = document.getElementById("reconnect");
  const cadBtn = document.getElementById("cad");
  cadBtn.disabled = true;

  window.__tekViewerFail = function (text, canReconnect, statusText) {
    message.textContent = text;
    reconnectBtn.style.display = canReconnect ? "" : "none";
    if (statusText) statusEl.textContent = statusText;
    overlay.classList.add("visible");
  };

  reconnectBtn.addEventListener("click", () => location.reload());

  // Export lives in the window host (pywebview), not the page: only the
  // Controller process holds the signing secret. Without that host the button
  // stays disabled instead of pretending to work.
  let host = (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
  const exportBtn = document.getElementById("export");
  const exportOverlayBtn = document.getElementById("export-overlay");
  exportBtn.disabled = !host;
  exportOverlayBtn.disabled = !host;
  let exporting = false;

  function setExportButtons(enabled) {
    exportBtn.disabled = !enabled || !host;
    exportOverlayBtn.disabled = !enabled || !host;
  }

  function showExportStatus(state) {
    if (!state) return;
    const percent = (typeof state.percent === "number")
      ? "  " + Math.round(state.percent) + "%" : "";
    statusEl.textContent = (state.message || "Exporting…") + percent;
  }

  async function runExport() {
    if (!host || exporting) return;
    exporting = true;
    setExportButtons(false);
    statusEl.textContent = "Exporting the disk on the runtime…";
    try {
      let state = await host.start_export();
      showExportStatus(state);
      while (state && state.state === "running") {
        await new Promise((resolve) => setTimeout(resolve, 700));
        state = await host.export_status();
        showExportStatus(state);
      }
      if (state && state.state === "done") {
        statusEl.textContent = "Export complete — saved to " + (state.folder || "your QCOW2 library");
      } else if (state && state.state === "error") {
        statusEl.textContent = "Export failed — " + (state.message || "unknown error");
      }
    } catch (error) {
      statusEl.textContent = "Export failed — " + error;
    } finally {
      exporting = false;
      setExportButtons(true);
    }
  }

  exportBtn.addEventListener("click", runExport);
  exportOverlayBtn.addEventListener("click", runExport);
  window.addEventListener("pywebviewready", () => {
    if (window.pywebview && window.pywebview.api) {
      host = window.pywebview.api;
      exportBtn.disabled = !host;
      exportOverlayBtn.disabled = !host;
    }
  });
  document.getElementById("full").addEventListener("click", async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch (error) {
      // Fullscreen can be denied by the host/window policy; never create an
      // unhandled rejection or hide an otherwise working guest display.
      statusEl.textContent = "Fullscreen unavailable";
    }
  });

  window.__tekBoot = setTimeout(function () {
    if (statusEl.textContent === "Connecting...") {
      window.__tekViewerFail(
        "The viewer client could not be loaded from the runtime.", true,
        "Client unavailable"
      );
    }
  }, 15000);
</script>
<script type="module" nonce="__NONCE__">
const PASSWORD = __PASSWORD__;
const screen = document.getElementById("screen");
let rfb = null;
let connected = false;
let RFB = null;

try {
  ({ default: RFB } = await import("/core/rfb.js"));
} catch (error) {
  window.__tekViewerFail(
    "The viewer client could not be loaded from the runtime.", true,
    "Client unavailable"
  );
}

if (RFB) {
  clearTimeout(window.__tekBoot);
  function focusGuest() { if (connected && rfb) rfb.focus(); }

  const scheme = location.protocol === "https:" ? "wss" : "ws";
  rfb = new RFB(screen, scheme + "://" + location.host + "/websockify", {
    shared: true,
    credentials: { password: PASSWORD },
  });
  rfb.scaleViewport = true;
  rfb.clipViewport = false;
  rfb.resizeSession = false;

  rfb.addEventListener("connect", () => {
    connected = true;
    cadBtn.disabled = false;
    overlay.classList.remove("visible");
    message.textContent = "";
    statusEl.textContent = "Connected";
    rfb.focus();
  });
  rfb.addEventListener("disconnect", (event) => {
    connected = false;
    cadBtn.disabled = true;
    const clean = event.detail && event.detail.clean;
    const text = clean ? "Disconnected" : "Connection lost";
    window.__tekViewerFail(clean
      ? "The display session ended. The guest VM state is controlled by the runtime."
      : "The display connection was lost. The guest VM may still be running.", true, text);
  });
  rfb.addEventListener("securityfailure", () => {
    connected = false;
    cadBtn.disabled = true;
    window.__tekViewerFail(
      "The VNC server rejected this session's credentials.", true,
      "Authentication failed"
    );
  });
  rfb.addEventListener("credentialsrequired", () => {
    connected = false;
    cadBtn.disabled = true;
    window.__tekViewerFail(
      "The VNC server requested credentials this session cannot supply.", false,
      "Authentication required"
    );
  });

  cadBtn.addEventListener("click", () => {
    if (!connected || !rfb) return;
    try {
      rfb.sendCtrlAltDel();
    } catch (error) {
      window.__tekViewerFail(
        "Ctrl+Alt+Del could not be sent. Reconnect and try again.", true,
        "Input failed"
      );
    } finally {
      focusGuest();
    }
  });
  window.addEventListener("focus", focusGuest);
}
</script>
</body>
</html>
"""


def render_viewer_page(secret: bytes, tunnel_host: str) -> tuple[str, dict[str, str]]:
    """Return ``(html, headers)`` for the native viewer window.

    ``tunnel_host`` is used only in the Content-Security-Policy; the page itself
    derives its WebSocket URL from ``location.host`` so no host string is ever
    interpolated into script.
    """
    nonce = secrets.token_urlsafe(16)
    html = (
        _PAGE.replace("__NONCE__", nonce)
        .replace("__PASSWORD__", json.dumps(vnc_password(secret)))
    )
    headers = {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": (
            "default-src 'none'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            f"style-src 'nonce-{nonce}'; "
            "img-src 'self' data: blob:; "
            f"connect-src 'self' wss://{tunnel_host} ws://{tunnel_host}; "
            "font-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        ),
    }
    return html, headers
