"""Ed25519 node identity and signed X25519 encryption descriptors."""
from __future__ import annotations

import base64
import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, x25519

from .models import MeshError


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


class NodeIdentity:
    """Long-term identity plus a separate public encryption key."""

    def __init__(self, identity_private=None, encryption_private=None, *, host="127.0.0.1", port=0):
        self.identity_private = identity_private or ed25519.Ed25519PrivateKey.generate()
        self.encryption_private = encryption_private or x25519.X25519PrivateKey.generate()
        self.host, self.port = host, port

    @property
    def identity_public_bytes(self) -> bytes:
        return self.identity_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )

    @property
    def encryption_public_bytes(self) -> bytes:
        return self.encryption_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )

    @property
    def node_id(self) -> str:
        return "node_" + hashlib.sha256(self.identity_public_bytes).hexdigest()[:16]

    def sign(self, data: bytes) -> bytes:
        return self.identity_private.sign(data)

    def save_private(self, path, *, host=None, port=None) -> None:
        """Local test-node key custody (unencrypted, owner-only file).

        Production deployments need an OS secret store instead of this helper.
        """
        import os
        from pathlib import Path

        path = Path(path)
        data = {
            "identity_private": b64(self.identity_private.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )),
            "encryption_private": b64(self.encryption_private.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )),
            "host": self.host if host is None else host,
            "port": self.port if port is None else port,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data), encoding="utf-8")
        if os.name == "posix":
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        if os.name == "posix":
            os.chmod(path, 0o600)

    @classmethod
    def load_private(cls, path) -> "NodeIdentity":
        from pathlib import Path

        data = json.loads(Path(path).read_text(encoding="utf-8"))
        identity = ed25519.Ed25519PrivateKey.from_private_bytes(unb64(data["identity_private"]))
        encryption = x25519.X25519PrivateKey.from_private_bytes(unb64(data["encryption_private"]))
        return cls(identity, encryption, host=data["host"], port=int(data["port"]))

    def descriptor(self, *, provider="local", trust="standard", capabilities=None) -> dict:
        body = {
            "node_id": self.node_id, "host": self.host, "port": self.port,
            "identity_key": b64(self.identity_public_bytes),
            "encryption_key": b64(self.encryption_public_bytes),
            "provider": provider, "trust": trust,
            "capabilities": sorted(capabilities or ["relay", "endpoint"]),
        }
        body["signature"] = b64(self.sign(canonical(body)))
        return body


def verify_descriptor(descriptor: dict) -> bool:
    try:
        signature = unb64(descriptor["signature"])
        body = {k: v for k, v in descriptor.items() if k != "signature"}
        expected_id = "node_" + hashlib.sha256(unb64(body["identity_key"])).hexdigest()[:16]
        if body["node_id"] != expected_id:
            return False
        public = ed25519.Ed25519PublicKey.from_public_bytes(unb64(body["identity_key"]))
        public.verify(signature, canonical(body))
        # Parse both keys now so malformed descriptors fail closed.
        x25519.X25519PublicKey.from_public_bytes(unb64(body["encryption_key"]))
        return True
    except (KeyError, ValueError, TypeError, InvalidSignature):
        return False


def identity_public(descriptor: dict):
    return ed25519.Ed25519PublicKey.from_public_bytes(unb64(descriptor["identity_key"]))


def encryption_public(descriptor: dict):
    return x25519.X25519PublicKey.from_public_bytes(unb64(descriptor["encryption_key"]))
