"""Reproducible local MESH vs Direct TLS benchmark (not a provider benchmark).

Run from packages/ten-mesh with PYTHONPATH including tests:
  python ../../tools/mesh/local_benchmark.py --output ../../docs/mesh/benchmark-results.json
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import socket
import ssl
import statistics
import struct
import tempfile
import threading
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.models import Route
from ten_mesh.relay import RelayServer
from ten_mesh.route import MeshApplication, open_direct, open_multi


def certificate(directory: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(datetime.datetime.now(datetime.timezone.utc))
        .not_valid_after(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return cert_path, key_path


class TlsEchoServer:
    def __init__(self, directory):
        cert, key = certificate(directory)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            try:
                connection = self.context.wrap_socket(raw, server_side=True)
                while True:
                    header = connection.recv(4)
                    if not header:
                        break
                    size = struct.unpack("!I", header)[0]
                    payload = b""
                    while len(payload) < size:
                        chunk = connection.recv(size - len(payload))
                        if not chunk:
                            break
                        payload += chunk
                    connection.sendall(struct.pack("!I", len(payload)) + payload)
                connection.close()
            except Exception:
                pass

    def stop(self):
        self.running = False
        self.listener.close()


def tls_client(port):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # transport comparison only, not identity parity
    return context.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5),
                               server_hostname="localhost")


def tls_send(sock, payload):
    sock.sendall(struct.pack("!I", len(payload)) + payload)
    header = sock.recv(4)
    size = struct.unpack("!I", header)[0]
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise RuntimeError("TLS echo closed")
        data += chunk
    return data


def measure(open_session, send, close, *, interactive_samples=10, bulk_samples=3):
    started = time.perf_counter()
    session = open_session()
    setup_ms = (time.perf_counter() - started) * 1000
    rtts, failures = [], 0
    for _ in range(interactive_samples):
        payload = b"x" * 64
        before = time.perf_counter()
        try:
            if send(session, payload) != payload:
                failures += 1
            else:
                rtts.append((time.perf_counter() - before) * 1000)
        except Exception:
            failures += 1
    bulk_bytes, bulk_failures = 0, 0
    bulk_started = time.perf_counter()
    for _ in range(bulk_samples):
        payload = b"y" * 65536
        try:
            if send(session, payload) == payload:
                bulk_bytes += len(payload)
            else:
                bulk_failures += 1
        except Exception:
            bulk_failures += 1
    bulk_s = max(time.perf_counter() - bulk_started, 1e-9)
    reconnect_started = time.perf_counter()
    close(session)
    second = open_session()
    reconnect_ms = (time.perf_counter() - reconnect_started) * 1000
    close(second)
    return {
        "setup_ms": setup_ms,
        "rtt_ms": statistics.mean(rtts) if rtts else None,
        "jitter_ms": statistics.pstdev(rtts) if len(rtts) > 1 else None,
        "interactive_failures": failures,
        "bulk_failures": bulk_failures,
        "bulk_mbps": (bulk_bytes * 8 / bulk_s) / 1_000_000,
        "reconnect_ms": reconnect_ms,
        "samples": interactive_samples + bulk_samples,
    }


def mesh_case(hops):
    directory = NodeDirectory()
    controller = NodeIdentity()
    directory.register(controller.descriptor(), trusted=True)
    servers = []

    def start(endpoint=False):
        identity = NodeIdentity()
        application = MeshApplication(identity, directory) if endpoint else None
        server = RelayServer(identity, directory, application=application)
        server.start()
        servers.append(server)
        descriptor = identity.descriptor()
        directory.register(descriptor, trusted=True)
        directory.update_health(descriptor["node_id"], available=True)
        return descriptor["node_id"]

    relays = [start() for _ in range(hops)]
    endpoint = start(endpoint=True)
    route = Route("multi" if hops else "direct", endpoint, relay_ids=tuple(relays))
    try:
        return measure(
            lambda: open_multi(controller, directory, route) if hops else open_direct(controller, directory, route),
            lambda session, payload: session.send(payload),
            lambda session: session.close(),
        )
    finally:
        for server in servers:
            server.stop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    cpu_started = time.process_time()
    results = {}
    with tempfile.TemporaryDirectory() as directory:
        tls = TlsEchoServer(Path(directory))
        try:
            results["direct_tls"] = measure(
                lambda: tls_client(tls.port), tls_send, lambda sock: sock.close(),
            )
        finally:
            tls.stop()
    for hops in (0, 2, 3):
        results[f"mesh_{'direct' if hops == 0 else f'{hops}_hop'}"] = mesh_case(hops)
    report = {
        "classification": "LOCAL SINGLE-HOST BENCHMARK; NOT independent-host/provider",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "platform": platform.platform(), "python": platform.python_version(),
        "cpu_count": os.cpu_count(), "process_cpu_seconds": time.process_time() - cpu_started,
        "interactive_payload_bytes": 64, "bulk_payload_bytes": 65536,
        "interactive_samples": 10, "bulk_samples": 3,
        "direct_tls_identity_note": "self-signed TLS transport only; not identity parity",
        "results": results,
        "not_run": ["independent-host", "real-provider", "multi-container", "Tor", "WireGuard"],
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
