"""Security, downgrade, revocation, malformed input and migration tests."""
from __future__ import annotations

import socket
import struct

import pytest

from ten_mesh.client import MeshClient
from ten_mesh.crypto import SecureChannel
from ten_mesh.metrics import probe_session
from ten_mesh.models import MeshError, PrivacyLevel, Route
from ten_mesh.route import open_direct
from ten_mesh.routing import AdaptiveRouteEngine
from tests.test_local_network import Network


@pytest.fixture
def network():
    net = Network()
    yield net
    net.stop()


def test_frame_size_limit_resists_memory_exhaustion():
    channel = SecureChannel(b"a" * 32, b"b" * 32)
    with pytest.raises(MeshError) as exc:
        channel.encrypt(b"x" * (1024 * 1024 + 1))
    assert exc.value.code == "FRAME_TOO_LARGE"


def test_wrong_pinned_endpoint_is_rejected(network):
    endpoint = network.node(endpoint=True)
    other = network.node(endpoint=True)
    # Connect to the first address while pinning the second identity.
    first = network.directory.descriptor(endpoint)
    pinned = network.directory.descriptor(other)
    with pytest.raises(MeshError) as exc:
        from ten_mesh.transport import connect

        connect(network.controller, host=first["host"], port=first["port"],
                peer_descriptor=pinned)
    assert exc.value.code in ("WRONG_NODE", "CONNECTION_CLOSED")


def test_revoked_controller_cannot_open_a_session(network):
    endpoint = network.node(endpoint=True)
    network.directory.revoke(network.controller.node_id)
    with pytest.raises(MeshError):
        open_direct(network.controller, network.directory, Route("direct", endpoint))


def test_malformed_handshake_does_not_start_a_session(network):
    endpoint = network.node(endpoint=True)
    descriptor = network.directory.descriptor(endpoint)
    client = socket.create_connection((descriptor["host"], descriptor["port"]), timeout=2)
    client.sendall(struct.pack("!I", 4) + b"nope")
    client.close()  # server must reject and remain alive for a valid session
    session = open_direct(network.controller, network.directory, Route("direct", endpoint))
    assert session.send(b"still-alive") == b"still-alive"
    session.close()


def test_revocation_stops_an_already_open_route(network):
    relay = network.node()
    endpoint = network.node(endpoint=True)
    from ten_mesh.route import open_multi

    session = open_multi(
        network.controller, network.directory,
        Route("multi", endpoint, relay_ids=(relay,)),
    )
    assert session.send(b"before") == b"before"
    network.directory.revoke(relay)
    with pytest.raises(MeshError) as exc:
        session.send(b"after")
    assert exc.value.code == "UNAUTHORIZED_NODE"
    session.close()


def test_route_migration_establishes_a_new_session_before_closing_the_old_one(network):
    relay_a = network.node()
    relay_b = network.node()
    relay_c = network.node()
    endpoint = network.node(endpoint=True)
    client = MeshClient(network.controller, network.directory)
    first = client.open_route(Route("multi", endpoint, relay_ids=(relay_a, relay_b)))
    assert first.send(b"before") == b"before"
    replacement = Route("multi", endpoint, relay_ids=(relay_b, relay_c))
    migrated = client.migrate(first, replacement)
    assert migrated.send(b"after") == b"after"
    migrated.close()


def test_maximum_privacy_cannot_be_downgraded_by_a_route_failure(network):
    network.node()
    endpoint = network.node(endpoint=True)
    engine = AdaptiveRouteEngine(network.directory)
    with pytest.raises(MeshError) as exc:
        engine.choose(endpoint, PrivacyLevel.MAXIMUM)
    assert exc.value.code == "NO_SECURE_ROUTE"


def test_sealed_extension_cannot_be_replayed_for_another_route(network):
    from ten_mesh.relay import RelayServer

    with pytest.raises(MeshError) as exc:
        RelayServer._validate_extend("b" * 32, {"route_id": "a" * 32})
    assert exc.value.code == "ROUTE_MISMATCH"


def test_local_probe_reports_observed_metrics_not_provider_benchmarks(network):
    endpoint = network.node(endpoint=True)
    session = open_direct(network.controller, network.directory, Route("direct", endpoint))
    result = probe_session(session, samples=3, payload_bytes=256)
    assert result.samples == 3 and result.failures == 0
    assert result.rtt_ms > 0 and result.throughput_mbps > 0
    assert result.packet_loss == 0
    session.close()
