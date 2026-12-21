# Network and Display Troubleshooting

## Native display does not open

Read `VIEWER_UNSUPPORTED`; TEN no longer falls back to a browser tab.

- Windows: install/repair Microsoft WebView2 Runtime.
- Linux: install GTK3, WebKitGTK and GIRepository bindings; on a headless host a
  real display is also required (X11 or Wayland).
- macOS: WKWebView must be available. A terminal-only session is not a native
  display verification.

The display child reports backend import failures in `tek-viewer.log` under the
system temp directory. That log may contain URLs; do not share it without
redaction.

## Tunnel/connection failures

- Confirm the notebook is running and the exact tunnel hostname, not an old one.
- Re-fetch the descriptor; expired descriptors and stale sessions are different
  failures from DNS or tunnel interruption.
- `AUTH_FAILED` means a signing/cookie/key mismatch, not proof that the tunnel is
  down. Do not paste API keys into logs, URLs or issue reports.
- `TUNNEL_FAILED` indicates transport creation/timeout. Check DNS, outbound
  HTTPS, proxy/firewall policy, and Cloudflare reachability.
- Reconnect before re-running mutating operations. Signed request nonces are
  single-use, so replaying an old request is rejected by design.

## Runtime restart and recovery

Fetch a fresh descriptor and let API Key Sync reconcile the vault. Do not delete
the vault or generate a new runtime just because a tunnel changed. A Runtime
without persistent storage cannot promise key recovery after its session ends.

## SENTRY unavailable

SENTRY requires Linux Runtime capabilities (CAP_NET_ADMIN, TAP, nftables and
dnsmasq). Unsupported/failed/isolated means the guest has `restrict=on` and no
public egress, not that it is protected online. Never replace this with
unrestricted slirp to make the Internet appear to work.

## Safe logs to share

Share error codes, platform version, runtime provider type, and redacted event
logs only. Remove hostnames if private, descriptors, API keys, session cookies,
VNC passwords, kickoff URLs and user file contents.
