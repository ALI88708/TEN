"""Signed node registration, explicit trust, health and revocation."""
from __future__ import annotations

import threading

from .identity import verify_descriptor
from .models import MeshError, NodeMetrics


class NodeDirectory:
    """A directory is discovery, not proof of honesty or Sybil resistance."""

    def __init__(self):
        self._nodes: dict[str, dict] = {}
        self._lock = threading.RLock()

    def register(
        self, descriptor: dict, *, trusted: bool,
        trust: str = "standard", independence_attested: bool = False,
    ) -> dict:
        """Register a signed node with operator-supplied trust metadata.

        The descriptor's own ``trust`` claim is never authoritative. Provider
        labels and independence attestations are separate inputs, not proof by
        themselves of infrastructure independence.
        """
        if not verify_descriptor(descriptor):
            raise MeshError("INVALID_DESCRIPTOR", "The node descriptor signature is invalid.")
        if trust not in ("unknown", "standard", "verified"):
            raise MeshError("INVALID_TRUST", "Trust must be unknown, standard or verified.")
        node_id = descriptor["node_id"]
        endpoint = (descriptor["host"], int(descriptor["port"]))
        with self._lock:
            existing = self._nodes.get(node_id)
            if existing and existing["descriptor"] != descriptor:
                raise MeshError("IDENTITY_CONFLICT", "The node identity changed unexpectedly.")
            if endpoint[1] != 0:
                for other_id, node in self._nodes.items():
                    other = node["descriptor"]
                    if other_id != node_id and (other["host"], int(other["port"])) == endpoint:
                        raise MeshError(
                            "ENDPOINT_CONFLICT",
                            "Another node identity already owns this host/port endpoint.",
                        )
            self._nodes[node_id] = {
                "descriptor": dict(descriptor), "trusted": bool(trusted),
                "trust": trust if trusted else "unknown",
                "independence_attested": bool(independence_attested),
                "revoked": False, "available": False, "metrics": NodeMetrics(),
            }
            return dict(self._nodes[node_id])

    def revoke(self, node_id: str) -> None:
        with self._lock:
            self.require(node_id)
            self._nodes[node_id]["revoked"] = True
            self._nodes[node_id]["available"] = False

    def update_health(self, node_id: str, *, available: bool, metrics: NodeMetrics | None = None) -> None:
        with self._lock:
            self.require(node_id)
            if not self._nodes[node_id]["revoked"]:
                self._nodes[node_id]["available"] = bool(available)
            if metrics is not None:
                self._nodes[node_id]["metrics"] = metrics

    def require(self, node_id: str) -> dict:
        try:
            return self._nodes[node_id]
        except KeyError as exc:
            raise MeshError("UNKNOWN_NODE", f"Unknown MESH node: {node_id}") from exc

    def require_unrevoked(self, node_id: str) -> dict:
        node = self.require(node_id)
        if node["revoked"] or not node["trusted"]:
            raise MeshError("UNAUTHORIZED_NODE", "This node is revoked or untrusted.")
        return node["descriptor"]

    def require_available(self, node_id: str) -> dict:
        self.require_unrevoked(node_id)
        node = self.require(node_id)
        if not node["available"]:
            raise MeshError("NODE_UNAVAILABLE", "The requested endpoint is unavailable.")
        return node["descriptor"]

    def descriptor(self, node_id: str) -> dict:
        return dict(self.require(node_id)["descriptor"])

    def available_relays(self) -> list[dict]:
        with self._lock:
            return [
                dict(node) for node in self._nodes.values()
                if node["available"] and node["trusted"] and not node["revoked"]
                and node["trust"] in ("standard", "verified")
                and "relay" in node["descriptor"]["capabilities"]
            ]
