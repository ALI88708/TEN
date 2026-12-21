"""frp-based relay client (frpc) for the notebook-hosted runtime.

The User-Owned Relay allows the user's own Windows/Linux machine to act as
a public relay server instead of depending on Cloudflare Quick Tunnel.

Architecture:
  User's machine (frps) ←── outbound TCP ──── notebook host (frpc)
                              port 7000
  Controller connects to localhost:16080 (relayed to the host's authproxy:6080)

Requirements on user's machine:
  - Public IP address (or port-forwarding to their machine)
  - Port 7000 open for inbound frpc connections
  - frps running (managed by RelayManager in tek-controller)

Requirements on the notebook host:
  - frpc binary (downloaded here)
  - TEN_RELAY_HOST set to the user's public IP/hostname
  - TEN_RELAY_PORT set to the frps bind port (default 7000)
  - TEN_RELAY_TOKEN set to the session-derived relay token
  (legacy TEK_RELAY_* names are still accepted)

NOT REQUIRED: Cloudflare account, external VPS, or any paid service.
LIMITATION: If the user's machine is behind CGNAT or a firewall that blocks
  inbound connections, the relay cannot work. See RelayManager for the
  NAT check that runs on the controller side.
"""
from __future__ import annotations

import os
import platform
import stat
import subprocess
import tempfile
import time
import urllib.request

_FRP_VERSION = "0.60.0"   # pin to a known-good release
_PROC: subprocess.Popen | None = None
_CONFIG_FILE: str | None = None
_CA_FILE: str | None = None

# Map (system, machine) → frp archive name
_FRP_PLATFORMS = {
    ("Linux",  "x86_64"):  f"frp_{_FRP_VERSION}_linux_amd64",
    ("Linux",  "aarch64"): f"frp_{_FRP_VERSION}_linux_arm64",
}

_FRP_BASE_URL = (
    f"https://github.com/fatedier/frp/releases/download/"
    f"v{_FRP_VERSION}/"
)


def _frpc_path() -> str:
    return f"/tmp/tek-frpc-{_FRP_VERSION}"


def ensure_frpc() -> str:
    """Download frpc if not already present. Returns the binary path."""
    dest = _frpc_path()
    if os.path.exists(dest) and os.path.getsize(dest) > 1_000_000:
        return dest

    system  = platform.system()
    machine = platform.machine()
    key     = (system, machine)
    if key not in _FRP_PLATFORMS:
        raise RuntimeError(
            f"No frpc binary for {system}/{machine}. "
            "Supported: Linux x86_64, Linux aarch64."
        )

    archive_name = _FRP_PLATFORMS[key]
    url          = _FRP_BASE_URL + archive_name + ".tar.gz"
    archive      = f"/tmp/{archive_name}.tar.gz"

    print(f"  Downloading frpc ({_FRP_VERSION}) …")
    r = subprocess.run(
        ["curl", "-fsSL", "--retry", "3", "-o", archive, url],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"frpc download failed: {r.stderr[:500]}")

    # Extract just the frpc binary
    subprocess.run(
        ["tar", "-xzf", archive, "-C", "/tmp/",
         f"{archive_name}/frpc", "--strip-components=1"],
        check=True, capture_output=True,
    )
    extracted = f"/tmp/frpc"
    if os.path.exists(extracted):
        os.rename(extracted, dest)
    else:
        raise RuntimeError("frpc binary not found after extraction.")

    os.chmod(dest, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP |
             stat.S_IROTH | stat.S_IXOTH)
    os.remove(archive)
    return dest


def _write_tls_ca() -> tuple[str | None, str]:
    """Write the controller-provided CA PEM (0600) and return (path, server_name).

    Returns (None, server_name) for legacy controllers that do not send a CA:
    the connection is still TLS-encrypted but the server identity is not
    verified, which is reported honestly instead of being called "secure".
    """
    import base64

    server_name = (
        os.environ.get("TEN_RELAY_TLS_SERVER_NAME")
        or os.environ.get("TEK_RELAY_TLS_SERVER_NAME", "ten-relay.local")
    )
    ca_b64 = os.environ.get("TEN_RELAY_CA_PEM") or os.environ.get("TEK_RELAY_CA_PEM", "")
    if not ca_b64:
        return None, server_name
    try:
        pem = base64.b64decode(ca_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"TEN_RELAY_CA_PEM is not valid base64: {exc}") from exc
    if b"BEGIN CERTIFICATE" not in pem:
        raise RuntimeError("TEN_RELAY_CA_PEM does not contain a PEM certificate.")
    global _CA_FILE
    fd, path = tempfile.mkstemp(prefix="tek-relay-ca-", suffix=".pem")
    with os.fdopen(fd, "wb") as stream:
        stream.write(pem)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    _CA_FILE = path
    return path, server_name


def _write_config(
    server_addr: str,
    server_port: int,
    relay_token: str,
    authproxy_port: int = 6080,
    relay_authproxy_port: int = 16080,
    ca_path: str | None = None,
    server_name: str = "ten-relay.local",
) -> str:
    """Write frpc TOML config and return path.

    transport.* keys must precede the [auth] table, otherwise TOML would nest
    them under auth and silently drop the TLS settings.
    """
    tls = "transport.tls.enable = true\n"
    if ca_path:
        tls += (
            f'transport.tls.trustedCaFile = "{ca_path}"\n'
            f'transport.tls.serverName = "{server_name}"\n'
        )
    config = f"""
serverAddr = "{server_addr}"
serverPort = {server_port}
{tls}
[auth]
method = "token"
token = "{relay_token}"

[[proxies]]
name = "tek-authproxy"
type = "tcp"
localIP = "127.0.0.1"
localPort = {authproxy_port}
remotePort = {relay_authproxy_port}
"""
    fd, path = tempfile.mkstemp(suffix=".toml", prefix="tek-frpc-")
    with os.fdopen(fd, "w") as f:
        f.write(config.strip())
    return path


def start(
    server_addr: str,
    server_port: int,
    relay_token: str,
    authproxy_port: int = 6080,
    relay_authproxy_port: int = 16080,
) -> None:
    """Start the frpc relay client. Idempotent."""
    global _PROC, _CONFIG_FILE

    if _PROC is not None and _PROC.poll() is None:
        print("  frpc already running — reusing.")
        return

    frpc   = ensure_frpc()
    ca_path, server_name = _write_tls_ca()
    config = _write_config(
        server_addr, server_port, relay_token,
        authproxy_port, relay_authproxy_port,
        ca_path=ca_path, server_name=server_name,
    )
    _CONFIG_FILE = config
    if ca_path:
        print(f"  Relay TLS: pinned to the session CA (serverName={server_name}).")
    else:
        print("  Relay TLS: encrypted, but the controller supplied no CA — "
              "server identity is NOT verified (legacy controller).")

    _PROC = subprocess.Popen(
        [frpc, "-c", config],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Give frpc time to connect
    for _ in range(20):
        time.sleep(0.5)
        if _PROC.poll() is not None:
            raise RuntimeError(
                f"frpc exited immediately (code {_PROC.returncode}). "
                "Check server_addr, server_port, and relay_token."
            )
        # frpc doesn't expose a local port we can probe, so we only know the
        # process stayed up.  Do NOT claim the relay is connected here —
        # reachability is verified when the controller actually connects.
    print(f"  frpc started (process alive) for {server_addr}:{server_port}")


def is_alive() -> bool:
    return _PROC is not None and _PROC.poll() is None


def stop() -> None:
    global _PROC, _CONFIG_FILE, _CA_FILE
    if _PROC and _PROC.poll() is None:
        _PROC.terminate()
        try:
            _PROC.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _PROC.kill()
            try:
                _PROC.wait(timeout=2)   # reap: never leave a zombie
            except subprocess.TimeoutExpired:
                pass
    _PROC = None
    if _CONFIG_FILE and os.path.exists(_CONFIG_FILE):
        try:
            os.remove(_CONFIG_FILE)
        except OSError:
            pass
    _CONFIG_FILE = None
    if _CA_FILE and os.path.exists(_CA_FILE):
        try:
            os.remove(_CA_FILE)
        except OSError:
            pass
    _CA_FILE = None
