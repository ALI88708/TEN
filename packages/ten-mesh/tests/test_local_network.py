"""REAL local TCP tests on 127.0.0.1, not provider or multi-server tests."""
from __future__ import annotations

import pytest

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.models import MeshError, Route
from ten_mesh.relay import RelayServer
from ten_mesh.route import MeshApplication, open_direct, open_multi


class Network:
    def __init__(self):
        self.directory = NodeDirectory()
        self.servers = []
        self.controller = NodeIdentity()
        self.directory.register(self.controller.descriptor(), trusted=True)

    def node(self, *, endpoint=False):
        identity = NodeIdentity()
        application = MeshApplication(identity, self.directory) if endpoint else None
        server = RelayServer(identity, self.directory, application=application)
        server.start()
        self.servers.append(server)
        descriptor = identity.descriptor()
        self.directory.register(descriptor, trusted=True)
        self.directory.update_health(descriptor["node_id"], available=True)
        return descriptor["node_id"]

    def stop(self):
        for server in self.servers:
            server.stop()


@pytest.fixture
def network():
    net = Network()
    yield net
    net.stop()


def test_direct_secure_connection_echoes_over_real_tcp(network):
    endpoint = network.node(endpoint=True)
    route = Route("direct", endpoint)
    session = open_direct(network.controller, network.directory, route)
    try:
        assert session.send(b"hello") == b"hello"
        assert session.send(b"second") == b"second"
    finally:
        session.close()


@pytest.mark.parametrize("hops", [2, 3])
def test_multi_hop_route_carries_e2e_data_over_real_tcp(network, hops):
    relays = [network.node() for _ in range(hops)]
    endpoint = network.node(endpoint=True)
    route = Route("multi", endpoint, relay_ids=tuple(relays))
    session = open_multi(network.controller, network.directory, route)
    try:
        assert session.send(b"private payload") == b"private payload"
        assert session.send(b"second packet") == b"second packet"
    finally:
        session.close()


def test_relay_failure_does_not_downgrade_to_direct(network):
    relay = network.node()
    endpoint = network.node(endpoint=True)
    route = Route("multi", endpoint, relay_ids=(relay,))
    session = open_multi(network.controller, network.directory, route)
    network.servers[0].stop()
    with pytest.raises(MeshError):
        session.send(b"must not fall back")
    session.close()


def test_reconnect_uses_a_new_secure_session(network):
    endpoint = network.node(endpoint=True)
    route = Route("direct", endpoint)
    first = open_direct(network.controller, network.directory, route)
    first_key = first.channel._write
    first.close()
    second = open_direct(network.controller, network.directory, route)
    try:
        assert second.channel._write is not first_key
        assert second.send(b"reconnected") == b"reconnected"
    finally:
        second.close()


def test_unknown_controller_cannot_authenticate(network):
    endpoint = network.node(endpoint=True)
    stranger = NodeIdentity()  # deliberately not registered
    with pytest.raises(MeshError):
        open_direct(stranger, network.directory, Route("direct", endpoint))
