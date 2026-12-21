"""Authenticated TCP transport and framed MESH channels (local prototype)."""
from __future__ import annotations

import json
import os
import socket
import struct
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519

from .crypto import MAX_FRAME_BYTES, SecureChannel
from .identity import b64, canonical, unb64
from .models import MeshError

_HANDSHAKE_LIMIT = 64 * 1024


def read_exact(sock: socket.socket, length: int) -> bytes:
    chunks = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise MeshError("CONNECTION_CLOSED", "The MESH peer closed the connection.")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def write_packet(sock: socket.socket, payload: bytes) -> None:
    if len(payload) > MAX_FRAME_BYTES + 24:
        raise MeshError("FRAME_TOO_LARGE", "MESH packet is too large.")
    sock.sendall(struct.pack("!I", len(payload)) + payload)


def read_packet(sock: socket.socket, *, plaintext=False) -> bytes:
    length = struct.unpack("!I", read_exact(sock, 4))[0]
    limit = _HANDSHAKE_LIMIT if plaintext else MAX_FRAME_BYTES + 24
    if length > limit:
        raise MeshError("FRAME_TOO_LARGE", "MESH packet exceeds its limit.")
    return read_exact(sock, length)


def write_plain_json(sock: socket.socket, message: dict) -> None:
    payload = canonical(message)
    if len(payload) > _HANDSHAKE_LIMIT:
        raise MeshError("HANDSHAKE_TOO_LARGE", "MESH handshake is too large.")
    sock.sendall(struct.pack("!I", len(payload)) + payload)


def read_plain_json(sock: socket.socket) -> dict:
    try:
        message = json.loads(read_packet(sock, plaintext=True))
    except ValueError as exc:
        raise MeshError("MALFORMED_HANDSHAKE", "Invalid MESH handshake JSON.") from exc
    if not isinstance(message, dict):
        raise MeshError("MALFORMED_HANDSHAKE", "MESH handshake must be an object.")
    return message


def _ephemeral_public(private) -> bytes:
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )


def _fresh_hello(identity, role: str) -> tuple[dict, object]:
    private = x25519.X25519PrivateKey.generate()
    message = {
        "role": role, "node_id": identity.node_id,
        "ephemeral": b64(_ephemeral_public(private)),
        "nonce": b64(os.urandom(16)), "timestamp": int(time.time()),
    }
    message["signature"] = b64(identity.sign(canonical(message)))
    return message, private


def _verify_hello(identity_public, message: dict) -> None:
    signature = unb64(message["signature"])
    unsigned = {key: value for key, value in message.items() if key != "signature"}
    identity_public.verify(signature, canonical(unsigned))
    if abs(time.time() - float(message["timestamp"])) > 30:
        raise MeshError("STALE_HANDSHAKE", "The MESH handshake is stale.")


class MeshConnection:
    def __init__(self, sock: socket.socket, channel: SecureChannel, peer_id: str):
        self.socket = sock
        self.channel = channel
        self.peer_id = peer_id

    def send_json(self, message: dict) -> None:
        write_packet(self.socket, self.channel.encrypt(canonical(message)))

    def recv_json(self) -> dict:
        try:
            message = json.loads(self.channel.decrypt(read_packet(self.socket)))
        except MeshError:
            raise
        except ValueError as exc:
            raise MeshError("MALFORMED_FRAME", "Invalid MESH frame JSON.") from exc
        if not isinstance(message, dict) or not isinstance(message.get("type"), str):
            raise MeshError("MALFORMED_FRAME", "MESH frame needs a type.")
        return message

    def close(self) -> None:
        try:
            self.socket.close()
        except OSError:
            pass


def connect(identity, *, host: str, port: int, peer_descriptor: dict, timeout=5.0) -> MeshConnection:
    """Mutually authenticated client handshake, then framed encrypted traffic."""
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        client_hello, private = _fresh_hello(identity, "client")
        write_plain_json(sock, client_hello)
        server_hello = read_plain_json(sock)
        if server_hello.get("node_id") != peer_descriptor["node_id"]:
            raise MeshError("WRONG_NODE", "The connected node is not the pinned peer.")
        from .identity import identity_public

        unsigned = {key: value for key, value in server_hello.items() if key != "signature"}
        identity_public(peer_descriptor).verify(
            unb64(server_hello["signature"]), canonical(client_hello) + canonical(unsigned),
        )
        if abs(time.time() - float(server_hello["timestamp"])) > 30:
            raise MeshError("STALE_HANDSHAKE", "The MESH handshake is stale.")
        transcript = canonical(client_hello) + canonical(server_hello)
        shared = private.exchange(
            x25519.X25519PublicKey.from_public_bytes(unb64(server_hello["ephemeral"]))
        )
        channel = SecureChannel.from_shared(shared, transcript, initiator=True)
        return MeshConnection(sock, channel, peer_descriptor["node_id"])
    except Exception:
        sock.close()
        raise


def accept(
    identity, sock: socket.socket, directory, *, expected_peer: str | None = None,
    replay_guard=None, handshake_timeout_s=5.0, idle_timeout_s=300.0,
) -> MeshConnection:
    """Server handshake with descriptor verification and mutual signatures."""
    sock.settimeout(handshake_timeout_s)
    try:
        client_hello = read_plain_json(sock)
        peer_id = client_hello.get("node_id", "")
        if expected_peer is not None and peer_id != expected_peer:
            raise MeshError("WRONG_NODE", "The client is not the expected pinned node.")
        descriptor = directory.require_unrevoked(peer_id)
        from .identity import identity_public

        _verify_hello(identity_public(descriptor), client_hello)
        if replay_guard is not None:
            replay_guard(client_hello)
        server_hello, private = _fresh_hello(identity, "server")
        # The server signs the complete transcript, preventing hello substitution.
        server_hello.pop("signature")
        server_hello["signature"] = b64(identity.sign(
            canonical(client_hello) + canonical(server_hello)
        ))
        write_plain_json(sock, server_hello)
        shared = private.exchange(
            x25519.X25519PublicKey.from_public_bytes(unb64(client_hello["ephemeral"]))
        )
        transcript = canonical(client_hello) + canonical(server_hello)
        channel = SecureChannel.from_shared(shared, transcript, initiator=False)
        sock.settimeout(idle_timeout_s)
        return MeshConnection(sock, channel, peer_id)
    except Exception:
        sock.close()
        raise
