"""Phase 5 security regressions: trust, ownership, replay and resource bounds."""
from __future__ import annotations

import pytest

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.models import MeshError, PrivacyLevel
from ten_mesh.relay import RelayServer
from ten_mesh.route import MeshApplication
from ten_mesh.routing import AdaptiveRouteEngine, RouteStabilizer


def test_self_declared_verified_is_not_operator_verified_trust():
    directory = NodeDirectory()
    endpoint = NodeIdentity()
    directory.register(endpoint.descriptor(), trusted=True)
    directory.update_health(endpoint.node_id, available=True)
    for _ in range(3):
        identity = NodeIdentity()
        # The node claims "verified" itself; no operator verification exists.
        directory.register(identity.descriptor(trust="verified"), trusted=True)
        directory.update_health(identity.node_id, available=True)
    with pytest.raises(MeshError) as exc:
        AdaptiveRouteEngine(directory).choose(endpoint.node_id, PrivacyLevel.MAXIMUM)
    assert exc.value.code == "NO_SECURE_ROUTE"


def test_maximum_requires_independence_attestation_not_provider_labels():
    directory = NodeDirectory()
    endpoint = NodeIdentity()
    directory.register(endpoint.descriptor(), trusted=True)
    directory.update_health(endpoint.node_id, available=True)
    for provider in ("a", "b", "c"):
        identity = NodeIdentity()
        directory.register(
            identity.descriptor(provider=provider, trust="verified"),
            trusted=True, trust="verified",
        )
        directory.update_health(identity.node_id, available=True)
    with pytest.raises(MeshError) as exc:
        AdaptiveRouteEngine(directory).choose(endpoint.node_id, PrivacyLevel.MAXIMUM)
    assert exc.value.code == "NO_SECURE_ROUTE"


def test_duplicate_endpoint_identity_is_a_registration_conflict():
    directory = NodeDirectory()
    first = NodeIdentity(host="127.0.0.1", port=7000)
    second = NodeIdentity(host="127.0.0.1", port=7000)
    directory.register(first.descriptor(), trusted=True)
    with pytest.raises(MeshError) as exc:
        directory.register(second.descriptor(), trusted=True)
    assert exc.value.code == "ENDPOINT_CONFLICT"


def test_route_owner_is_required_for_data_extend_and_close():
    relay = RelayServer(NodeIdentity(), NodeDirectory())
    with pytest.raises(MeshError) as exc:
        relay._assert_route_owner("a" * 32, object())
    assert exc.value.code in ("ROUTE_ACCESS_DENIED", "UNKNOWN_ROUTE")


def test_application_session_capacity_is_bounded():
    application = MeshApplication(NodeIdentity(), NodeDirectory())
    application._channels = {str(index): object() for index in range(application.max_sessions)}
    with pytest.raises(MeshError) as exc:
        application._claim_session("a" * 32)
    assert exc.value.code == "SESSION_LIMIT"


def test_route_stabilizer_rejects_margin_and_cooldown_flapping():
    from ten_mesh.models import Route

    current = Route("multi", "endpoint", relay_ids=("a", "b"), score=100)
    stabilizer = RouteStabilizer(cooldown_s=60, min_improvement=0.2)
    assert stabilizer.should_migrate(
        current, Route("multi", "endpoint", relay_ids=("c", "d"), score=95), now=100,
    ) is False
    assert stabilizer.should_migrate(
        current, Route("multi", "endpoint", relay_ids=("c", "d"), score=50), now=100,
    ) is True
    assert stabilizer.should_migrate(
        current, Route("multi", "endpoint", relay_ids=("c", "d"), score=50), now=120,
    ) is False


def test_private_identity_roundtrip_preserves_node_id(tmp_path):
    identity = NodeIdentity(host="127.0.0.1", port=7000)
    path = tmp_path / "node.json"
    identity.save_private(path)
    restored = NodeIdentity.load_private(path)
    assert restored.node_id == identity.node_id
    assert restored.descriptor()["encryption_key"] == identity.descriptor()["encryption_key"]


def test_handshake_replay_guard_rejects_duplicate_nonces():
    relay = RelayServer(NodeIdentity(), NodeDirectory())
    hello = {"nonce": "unique-nonce", "signature": "signature"}
    relay._claim_hello(hello)
    with pytest.raises(MeshError) as exc:
        relay._claim_hello(hello)
    assert exc.value.code == "REPLAYED_HANDSHAKE"
