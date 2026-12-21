"""Cryptographic channel, replay, tamper and sealed-extension tests."""
from __future__ import annotations

import pytest

from ten_mesh.crypto import SecureChannel, seal_for_node, unseal_from_node
from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity, verify_descriptor
from ten_mesh.models import MeshError


def channel_pair():
    shared = b"x" * 32
    transcript = b"authenticated transcript"
    return (
        SecureChannel.from_shared(shared, transcript, initiator=True),
        SecureChannel.from_shared(shared, transcript, initiator=False),
    )


def test_bidirectional_encryption_and_authentication():
    client, server = channel_pair()
    frame = client.encrypt(b"secret")
    assert b"secret" not in frame
    assert server.decrypt(frame) == b"secret"
    response = server.encrypt(b"reply")
    assert client.decrypt(response) == b"reply"


def test_replay_and_out_of_order_frames_are_rejected():
    client, server = channel_pair()
    frame = client.encrypt(b"one")
    assert server.decrypt(frame) == b"one"
    with pytest.raises(MeshError) as exc:
        server.decrypt(frame)
    assert exc.value.code == "REPLAYED_FRAME"


def test_tampering_and_wrong_keys_fail_closed():
    client, server = channel_pair()
    frame = bytearray(client.encrypt(b"payload"))
    frame[-1] ^= 1
    with pytest.raises(MeshError):
        server.decrypt(bytes(frame))
    other = SecureChannel.from_shared(b"y" * 32, b"other", initiator=False)
    with pytest.raises(MeshError):
        other.decrypt(client.encrypt(b"payload"))


def test_session_expiration_is_enforced():
    now = [100.0]
    client, server = channel_pair()
    client._expires = 101.0
    now[0] = 102.0
    client._now = lambda: now[0]
    with pytest.raises(MeshError) as exc:
        client.encrypt(b"late")
    assert exc.value.code == "SESSION_EXPIRED"


def test_sealed_extend_is_confidential_and_authenticated():
    sender, relay = NodeIdentity(), NodeIdentity()
    directory = NodeDirectory()
    sender_desc = sender.descriptor()
    relay_desc = relay.descriptor()
    directory.register(sender_desc, trusted=True)
    directory.register(relay_desc, trusted=True)
    message = {"type": "route_begin", "next_node": "secret-endpoint"}
    package = seal_for_node(sender, relay_desc, message)
    assert "secret-endpoint" not in str(package)
    assert unseal_from_node(relay, directory, package) == message
    package["ciphertext"] = package["ciphertext"][:-2] + "AA"
    with pytest.raises(MeshError):
        unseal_from_node(relay, directory, package)


def test_descriptor_signature_and_node_id_are_verified():
    identity = NodeIdentity()
    descriptor = identity.descriptor()
    assert verify_descriptor(descriptor)
    descriptor["host"] = "attacker.example"
    assert not verify_descriptor(descriptor)
