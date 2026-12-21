"""REAL multi-process tests. These are not independent-host/provider tests."""
from __future__ import annotations

import multiprocessing as mp
from concurrent.futures import ThreadPoolExecutor

import pytest

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.models import MeshError, Route
from ten_mesh.route import open_direct, open_multi

from tests.multiprocess_nodes import NodeProcess

pytestmark = pytest.mark.multiprocess


class ProcessNetwork:
    def __init__(self):
        self.controller = NodeIdentity()
        self.descriptors = [self.controller.descriptor()]
        self.directory = NodeDirectory()
        self.directory.register(self.controller.descriptor(), trusted=True)
        self.nodes = []
        self.pending = []

    def start(self, *, endpoint=False):
        import socket
        import tempfile

        identity = NodeIdentity()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            identity.port = probe.getsockname()[1]
        path = tempfile.NamedTemporaryFile(delete=False, suffix=".json").name
        identity.save_private(path)
        descriptor = identity.descriptor()
        self.descriptors.append(descriptor)
        self.pending.append((endpoint, path, descriptor))
        return descriptor["node_id"]

    def launch(self):
        for endpoint, path, expected in self.pending:
            node = NodeProcess(self.descriptors, path, endpoint=endpoint)
            assert node.descriptor == expected
            self.nodes.append(node)
            self.directory.register(node.descriptor, trusted=True)
            self.directory.update_health(node.node_id, available=True)

    def stop(self):
        for node in self.nodes:
            node.stop()


@pytest.fixture
def network():
    net = ProcessNetwork()
    yield net
    net.stop()


def test_multiprocess_direct_route(network):
    endpoint = network.start(endpoint=True)
    network.launch()
    session = open_direct(network.controller, network.directory, Route("direct", endpoint))
    assert session.send(b"direct-process") == b"direct-process"
    session.close()


@pytest.mark.parametrize("hops", [2, 3])
def test_multiprocess_multi_hop_routes(network, hops):
    relays = [network.start() for _ in range(hops)]
    endpoint = network.start(endpoint=True)
    network.launch()
    session = open_multi(
        network.controller, network.directory,
        Route("multi", endpoint, relay_ids=tuple(relays)),
    )
    assert session.send(b"multi-process") == b"multi-process"
    session.close()


def test_multiprocess_relay_failure_and_secure_migration(network):
    relay_a = network.start()
    relay_b = network.start()
    relay_c = network.start()
    endpoint = network.start(endpoint=True)
    network.launch()
    session = open_multi(
        network.controller, network.directory,
        Route("multi", endpoint, relay_ids=(relay_a, relay_b)),
    )
    assert session.send(b"before") == b"before"
    network.nodes[0].stop()
    with pytest.raises(MeshError):
        session.send(b"failure")
    session.close()
    replacement = open_multi(
        network.controller, network.directory,
        Route("multi", endpoint, relay_ids=(relay_b, relay_c)),
    )
    assert replacement.send(b"after") == b"after"
    replacement.close()


def test_multiprocess_concurrent_sessions(network):
    endpoint = network.start(endpoint=True)
    network.launch()

    def roundtrip(index):
        session = open_direct(network.controller, network.directory, Route("direct", endpoint))
        try:
            payload = f"session-{index}".encode()
            return session.send(payload) == payload
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert all(executor.map(roundtrip, range(4)))
