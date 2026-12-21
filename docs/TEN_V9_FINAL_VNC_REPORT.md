# TEN V9 Final — Native VNC Controls Report

**Date:** 2026-12-11
**Scope:** `tek_runtime/viewer.py` page hosted in the native WebView2 window, plus the Controller viewer process lifecycle.

## Control inventory and results

The current implementation defines two persistent toolbar buttons (**Ctrl+Alt+Del**, **Fullscreen**) and one recovery-overlay button (**Reconnect**). No other hidden toolbar buttons were found.

| Control | Intended function from implementation | Problem found | Fix | Test result |
|---|---|---|---|---|
| Ctrl+Alt+Del | Send noVNC `sendCtrlAltDel()` to the guest only while connected | Could be clicked before connection; send exceptions were unhandled; remained enabled after disconnect/auth failure | Disabled initially and on every failure path; connected-only guard; catch and show an actionable error without freezing | **PASS (automated JS)**: pre-connect sends 0, connected sends exactly 1, exception overlay works. Live guest receipt: **NOT VERIFIED** in this run |
| Fullscreen | Enter/leave browser fullscreen and preserve display/input | `requestFullscreen()` / `exitFullscreen()` Promise rejection was unhandled | Await both operations and report `Fullscreen unavailable` on denial | **PASS (automated JS)**: enter, exit, and rejected Promise cases |
| Reconnect | Reload the authenticated viewer to establish a fresh RFB connection | Static module import occurred before event wiring, so the button was unwired when noVNC failed to load | Reconnect is wired in independent bootstrap JS; module load uses guarded dynamic import | **PASS (automated JS)**: works when `/core/rfb.js` fails and after a disconnect event |
| Connection status | Reflect actual noVNC events, never a placeholder Connected state | Module-load failure could leave `Connecting...`; auth failures could leave stale status | Explicit `Client unavailable`, `Authentication failed`, `Authentication required`, `Disconnected`, and `Connection lost` states | **PASS (automated JS + existing HTTP tests)** |
| Display scaling/resize | noVNC scales the remote framebuffer into the available window | No new defect found | Kept `scaleViewport=true`, `clipViewport=false`, `resizeSession=false` | Existing page test **PASS**; live resize rendering **NOT VERIFIED** |
| Keyboard/mouse | noVNC RFB input over the authenticated WebSocket | No product change required | Preserved the working RFB path and focus behavior | Prior user-run keyboard evidence retained; current live keyboard/mouse **NOT VERIFIED** |
| Clipboard | No automatic host/guest clipboard sharing | None; no such sharing is implemented | Remains disabled; local Windows copy/paste is a separate explicit Controller action | **PASS by code-path review**; no guest clipboard channel added |
| Close viewer | Close only the native child window, never the VM | No new defect found | Preserved `ViewerLauncher` lifecycle | Existing Controller tests **PASS** |
| Reopen viewer | Fresh single-use kickoff for the same runtime session | Expired viewer cookie cannot be renewed by the page itself | Controller reopen path unchanged; limitation documented below | Existing launcher tests **PASS**; live reopen **NOT VERIFIED** |

## Verification commands

```powershell
cd packages/ten-runtime
python -m pytest -p no:cacheprovider tests/test_viewer_controls.py tests/test_viewer_page.py -q
# 11 passed
```

The four control scenarios execute the actual generated JavaScript with Node.js and a small DOM/RFB harness: module-load failure, normal operation, fullscreen rejection, and CAD failure. They are not represented as live WebView2/guest evidence.

## Remaining live-verification requirements

- A real provider + QEMU + Windows WebView2 session is required to prove guest receipt of Ctrl+Alt+Del, keyboard, mouse, resize redraw, and reconnect after an actual network interruption.
- Viewer cookies have a 15-minute lifetime. `Reconnect` reloads `/tek/viewer`; if that cookie has expired, the user must close the viewer and use **Open Display** in the Controller to mint a fresh single-use kickoff URL. This is a known recovery limitation, not a claim of indefinite in-window reconnection.
- Closing the Controller closes the native viewer child but does not stop the remote VM.
