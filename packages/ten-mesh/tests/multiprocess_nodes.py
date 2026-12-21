"""Spawn-safe relay process harness for real multi-process MESH tests."""
from __future__ import annotations

import multiprocessing as mp
import queue

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.relay import RelayServer
from ten_mesh.route import MeshApplication


def _node_main(endpoint, descriptors, identity_path, output):
    identity = NodeIdentity.load_private(identity_path)
    directory = NodeDirectory()
    for descriptor in descriptors:
        directory.register(descriptor, trusted=True)
    application = MeshApplication(identity, directory) if endpoint else None
    server = RelayServer(identity, directory, application=application)
    try:
        server.start()
        output.put(identity.descriptor())
        server._stop.wait()
    finally:
        server.stop()


class NodeProcess:
    def __init__(self, descriptors, identity_path, *, endpoint=False):
        self.output = mp.Queue()
        self.process = mp.Process(
            target=_node_main, args=(endpoint, descriptors, identity_path, self.output), daemon=True,
        )
        self.process.start()
        try:
            self.descriptor = self.output.get(timeout=15)
        except queue.Empty as exc:
            self.stop()
            raise RuntimeError("MESH node process did not start") from exc

    @property
    def node_id(self):
        return self.descriptor["node_id"]

    def stop(self):
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(timeout=5)
        self.output.close()
