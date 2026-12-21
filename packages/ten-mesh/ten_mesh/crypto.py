"""MESH cryptography built from reviewed primitives only.

X25519 supplies ephemeral ECDH, Ed25519 authenticates transcripts, HKDF-SHA256
separates directional keys, and ChaCha20-Poly1305 protects frames. No API key is
used as a data-encryption key. Sequence-derived nonces are unique per direction.
"""
from __future__ import annotations

import hashlib
import os
import struct
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .identity import b64, canonical, encryption_public, identity_public, unb64
from .models import MeshError

MAX_FRAME_BYTES = 1024 * 1024
DEFAULT_TTL_S = 3600


def _hkdf(secret: bytes, *, salt: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(secret)


def derive_link_keys(shared: bytes, transcript: bytes) -> tuple[bytes, bytes]:
    salt = hashlib.sha256(transcript).digest()
    return (
        _hkdf(shared, salt=salt, info=b"ten.mesh.link.client-server.v1"),
        _hkdf(shared, salt=salt, info=b"ten.mesh.link.server-client.v1"),
    )


class SecureChannel:
    def __init__(self, write_key: bytes, read_key: bytes, *, ttl_s=DEFAULT_TTL_S, now=time.time):
        self._write = ChaCha20Poly1305(write_key)
        self._read = ChaCha20Poly1305(read_key)
        self._write_seq = 0
        self._read_seq = 0
        self._expires = now() + ttl_s
        self._now = now

    @classmethod
    def from_shared(cls, shared: bytes, transcript: bytes, *, initiator: bool, **kwargs):
        client_key, server_key = derive_link_keys(shared, transcript)
        return cls(
            client_key if initiator else server_key,
            server_key if initiator else client_key,
            **kwargs,
        )

    def _check_live(self):
        if self._now() >= self._expires:
            raise MeshError("SESSION_EXPIRED", "This MESH session has expired.")

    def encrypt(self, plaintext: bytes) -> bytes:
        self._check_live()
        if len(plaintext) > MAX_FRAME_BYTES:
            raise MeshError("FRAME_TOO_LARGE", "MESH frame exceeds 1 MiB.")
        seq = self._write_seq
        self._write_seq += 1
        nonce = b"\0" * 4 + struct.pack("!Q", seq)
        aad = b"ten.mesh.frame.v1" + struct.pack("!Q", seq)
        return struct.pack("!Q", seq) + self._write.encrypt(nonce, plaintext, aad)

    def decrypt(self, frame: bytes) -> bytes:
        self._check_live()
        if len(frame) < 24 or len(frame) > MAX_FRAME_BYTES + 24:
            raise MeshError("MALFORMED_FRAME", "Invalid MESH frame length.")
        seq = struct.unpack("!Q", frame[:8])[0]
        if seq != self._read_seq:
            raise MeshError("REPLAYED_FRAME", "MESH frames must arrive exactly once and in order.")
        nonce = b"\0" * 4 + frame[:8]
        aad = b"ten.mesh.frame.v1" + frame[:8]
        try:
            plaintext = self._read.decrypt(nonce, frame[8:], aad)
        except InvalidTag as exc:
            raise MeshError("AUTH_FAILED", "MESH frame authentication failed.") from exc
        self._read_seq += 1
        return plaintext


def seal_for_node(identity, peer_descriptor: dict, message: dict) -> dict:
    """Encrypt a route-extension command for one relay only."""
    ephemeral = x25519.X25519PrivateKey.generate()
    ephemeral_public = ephemeral.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    shared = ephemeral.exchange(encryption_public(peer_descriptor))
    transcript = ephemeral_public + unb64(peer_descriptor["encryption_key"])
    key = _hkdf(shared, salt=hashlib.sha256(transcript).digest(),
                info=b"ten.mesh.sealed-extend.v1")
    sender = identity.node_id
    signed = canonical(message) + ephemeral_public
    plaintext = canonical({
        "sender": sender, "timestamp": int(time.time()), "message": message,
        "signature": b64(identity.sign(signed)),
    })
    nonce = os.urandom(12)
    ciphertext = ChaCha20Poly1305(key).encrypt(nonce, plaintext, ephemeral_public)
    return {"ephemeral": b64(ephemeral_public), "nonce": b64(nonce),
            "ciphertext": b64(ciphertext)}


def unseal_from_node(identity, peer_directory, package: dict) -> dict:
    ephemeral_public = unb64(package["ephemeral"])
    shared = identity.encryption_private.exchange(
        x25519.X25519PublicKey.from_public_bytes(ephemeral_public)
    )
    transcript = ephemeral_public + identity.encryption_public_bytes
    key = _hkdf(shared, salt=hashlib.sha256(transcript).digest(),
                info=b"ten.mesh.sealed-extend.v1")
    try:
        plaintext = ChaCha20Poly1305(key).decrypt(
            unb64(package["nonce"]), unb64(package["ciphertext"]), ephemeral_public,
        )
        import json

        payload = json.loads(plaintext)
        sender = payload["sender"]
        descriptor = peer_directory.require_unrevoked(sender)
        signed = canonical(payload["message"]) + ephemeral_public
        identity_public(descriptor).verify(unb64(payload["signature"]), signed)
        if abs(time.time() - float(payload["timestamp"])) > 30:
            raise MeshError("STALE_EXTEND", "The route extension is stale.")
        return payload["message"]
    except MeshError:
        raise
    except Exception as exc:
        raise MeshError("EXTEND_AUTH_FAILED", "Route extension authentication failed.") from exc
